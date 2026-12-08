#include "CanonicalMediaKit.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

static int row(void *ctx, int64_t n, int64_t pts, int num, int den, double score) {
    (void) ctx;
    return printf("%" PRId64 ",%" PRId64 ",%d,%d,%.17g\n", n, pts, num, den, score)<0;
}
static int jpeg(void *ctx, int64_t n, int64_t pts, int num, int den, int width, int height, const uint8_t *bytes, size_t size) {
    (void)ctx; (void)n; (void)pts; (void)num; (void)den; (void)width; (void)height;
    return fwrite(bytes,1,size,stdout)!=size;
}
int main(int argc,char **argv) {
    if (argc!=2 && argc!=3) return 2;
    char error[128]={0};
    int rc;
    if (argc==3) {
        char *end=NULL;
        int64_t index=strtoll(argv[2],&end,10);
        if (!end || end==argv[2] || *end || index<0) return 2;
        rc=sc_export_video(argv[1],&index,1,jpeg,NULL,error,sizeof(error));
    } else rc=sc_score_video(argv[1],row,NULL,error,sizeof(error));
    if (rc<0) fprintf(stderr,"%s: %s (%d)\n",sc_media_version(),error,rc);
    return rc<0;
}
