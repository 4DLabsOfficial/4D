#include <cuda.h>
#include <cuda_runtime.h>
#include "pm_sampling.h"
#include <unistd.h>
#include <cerrno>
#include <cstdint>
#include <ctime>
#include <cmath>
#include <csignal>
static constexpr int64_t second = 1000000000LL;
static int64_t monotonic_ns() {
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) std::abort();
    return int64_t(now.tv_sec) * second + now.tv_nsec;
}
static volatile sig_atomic_t done;
static void finish(int) { done=1; }
int main(int argc, char **argv) {
    if(argc!=2 || !getenv("CUDA_VISIBLE_DEVICES") || cuInit(0)!=CUDA_SUCCESS) return 1;
    int count=0;
    if(cuDeviceGetCount(&count)!=CUDA_SUCCESS || count!=1) return 2;
    std::signal(SIGTERM,finish);
    std::signal(SIGINT,finish);
    // Keep all diagnostics from the CUDA sample helpers off the telemetry pipe.
    std::cout.rdbuf(std::cerr.rdbuf());
    std::string chip;
    std::vector<uint8_t> available, config, counters;
    std::vector<const char*> metrics={"sm__cycles_active.avg.pct_of_peak_sustained_elapsed"};
    CuptiPmSampling::GetChipName(0,chip);
    CuptiPmSampling::GetCounterAvailabilityImage(0,available);
    CuptiProfilerHost host;
    host.SetUp(chip,available);
    host.CreateConfigImage(metrics,config);
    CUpti_Profiler_Host_Initialize_Params init{CUpti_Profiler_Host_Initialize_Params_STRUCT_SIZE};
    init.profilerType=CUPTI_PROFILER_TYPE_PM_SAMPLING;
    init.pChipName=chip.c_str();
    init.pCounterAvailabilityImage=available.data();
    CUPTI_API_CALL(cuptiProfilerHostInitialize(&init));
    auto handle=init.pHostObject;
    CuptiPmSampling pm;
    pm.SetUp(0);
    pm.EnablePmSampling(0);
    CUpti_PmSampling_SetConfig_Params cfg{CUpti_PmSampling_SetConfig_Params_STRUCT_SIZE};
    cfg.pPmSamplingObject=pm.GetPmSamplerObject();
    cfg.configSize=config.size();
    cfg.pConfig=config.data();
    cfg.hardwareBufferSize=8*1024*1024;
    cfg.samplingInterval=10000000;
    cfg.triggerMode=CUPTI_PM_SAMPLING_TRIGGER_MODE_GPU_TIME_INTERVAL;
    CUPTI_API_CALL(cuptiPmSamplingSetConfig(&cfg));
    pm.CreateCounterDataImage(1024,metrics,counters);
    pm.StartPmSampling();
    int64_t start = monotonic_ns();
    const int64_t deadline = start + second * std::atoll(argv[1]);
    int64_t next = start + second;
    while (!done && start < deadline) {
        const timespec wake{next/second, next%second};
        int rc;
        do {
            rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &wake, nullptr);
        } while (rc == EINTR && !done);
        if (done || rc != 0) break;
        const int64_t end = monotonic_ns();
        pm.DecodePmSamplingData(counters);
        CUpti_PmSampling_GetCounterDataInfo_Params info{CUpti_PmSampling_GetCounterDataInfo_Params_STRUCT_SIZE};
        info.pCounterDataImage=counters.data();
        info.counterDataImageSize=counters.size();
        CUPTI_API_CALL(cuptiPmSamplingGetCounterDataInfo(&info));
        double total=0;
        for(size_t i=0; i<info.numCompletedSamples; ++i) {
            double val=0;
            CUpti_Profiler_Host_EvaluateToGpuValues_Params ep{CUpti_Profiler_Host_EvaluateToGpuValues_Params_STRUCT_SIZE};
            ep.pHostObject=handle;
            ep.pCounterDataImage=counters.data();
            ep.counterDataImageSize=counters.size();
            ep.ppMetricNames=metrics.data();
            ep.numMetrics=1;
            ep.rangeIndex=i;
            ep.pMetricValues=&val;
            CUPTI_API_CALL(cuptiProfilerHostEvaluateToGpuValues(&ep));
            total+=val;
        }
        printf("SM2 %lld %lld %zu %.4f\n", static_cast<long long>(start),
               static_cast<long long>(end), info.numCompletedSamples,
               info.numCompletedSamples ? total/info.numCompletedSamples : NAN);
        if (fflush(stdout) != 0 || ferror(stdout)) break;  // The lease owner disconnected.
        pm.ResetCounterDataImage(counters);
        start = end;
        // Compensate for decode time, without a burst of short catch-up windows.
        next += second;
        if (next <= monotonic_ns() || next - end < second / 2) next = end + second;
    }
    pm.StopPmSampling();
    pm.DisablePmSampling();
    pm.TearDown();
    host.TearDown();
}
