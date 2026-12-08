#include "CanonicalMediaKit.h"
#include <libavcodec/avcodec.h>
#include <libavfilter/avfilter.h>
#include <libavfilter/buffersink.h>
#include <libavfilter/buffersrc.h>
#include <libavformat/avformat.h>
#include <libavutil/display.h>
#include <libavutil/error.h>
#include <libavutil/pixdesc.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    AVFormatContext *input;
    AVCodecContext *decoder, *jpeg;
    AVFilterGraph *graph;
    AVFilterContext *source, *sink;
    AVPacket *packet, *encoded;
    AVFrame *decoded, *image;
    AVStream *video;
    enum AVPixelFormat pixel_format;
    int input_width, input_height, rotation;
    int64_t ordinal;
    uint8_t *gray, *blurred;
    uint16_t *horizontal;
    size_t workspace;
    const int64_t *selection;
    size_t count, next;
    sc_frame_score_cb score;
    sc_frame_jpeg_cb receive;
    void *user;
} Run;

const char *sc_media_version(void) { return "ffmpeg-6.1.1-canonical-v1"; }

static int reflect(int i, int length) {
    return i < 0 ? -i : (i >= length ? 2 * length - 2 - i : i);
}

static double focus(Run *r, const AVFrame *f) {
    const int w = f->width, h = f->height;
    // This is the scalar OpenCV-compatible RGB luminance transform and a
    // two-pass sigma=1, 5-tap fixed-point smoothing with REFLECT_101 borders.
    const int kernel[5] = {14, 62, 104, 62, 14};
    for (int y = 0; y < h; ++y) {
        const uint8_t *line = f->data[0] + (ptrdiff_t)y * f->linesize[0];
        for (int x = 0; x < w; ++x) {
            r->gray[y*w+x] = (uint8_t)((9798*line[3*x] + 19235*line[3*x+1] + 3735*line[3*x+2] + 16384) >> 15);
        }
    }
    for (int y = 0; y < h; ++y) for (int x = 0; x < w; ++x) {
        int s = 0;
        for (int k = -2; k <= 2; ++k) s += kernel[k+2] * r->gray[y*w+reflect(x+k,w)];
        r->horizontal[y*w+x] = (uint16_t)s;
    }
    for (int y = 0; y < h; ++y) for (int x = 0; x < w; ++x) {
        int s = 0;
        for (int k = -2; k <= 2; ++k) s += kernel[k+2] * r->horizontal[reflect(y+k,h)*w+x];
        r->blurred[y*w+x] = (uint8_t)((s + 32768) >> 16);
    }
    int64_t lap_sum = 0, lap_square = 0, gradients = 0;
    const uint8_t *b = r->blurred;
    for (int y = 0; y < h; ++y) for (int x = 0; x < w; ++x) {
        int l=reflect(x-1,w),t=reflect(y-1,h)*w, rr=reflect(x+1,w),z=reflect(y+1,h)*w, m=y*w;
        int nw=b[t+l],n=b[t+x],ne=b[t+rr], west=b[m+l],c=b[m+x], east=b[m+rr], sw=b[z+l],s=b[z+x],se=b[z+rr];
        int lap = n+west+east+s-4*c;
        int gx = ne+2*east+se-nw-2*west-sw, gy = sw+2*s+se-nw-2*n-ne;
        lap_sum += lap; lap_square += lap*lap; gradients += gx*gx+gy*gy;
    }
    double size = (double)w*h, mean = lap_sum / size;
    double variance = fmax(0, lap_square/size - mean*mean);
    return expm1(0.5*log1p(variance) + 0.5*log1p(gradients/size));
}

static const char *orient(const AVStream *video, const AVFrame *frame, int *turned) {
    const AVFrameSideData *sd = av_frame_get_side_data(frame, AV_FRAME_DATA_DISPLAYMATRIX);
    size_t n = 0;
    const uint8_t *m = sd ? sd->data : av_stream_get_side_data(video, AV_PKT_DATA_DISPLAYMATRIX, &n);
    if (sd) n = sd->size;
    *turned = 0;
    if (!m || n < 9*sizeof(int32_t)) return "";
    int32_t a[9]; memcpy(a, m, sizeof(a));
    double angle = av_display_rotation_get(a);
    if (!isfinite(angle)) return NULL;
    int turns = (int)lround(-angle/90.0);
    if (fabs(angle + turns*90.) > .5) return NULL;  // Unsupported non-right-angle matrix.
    turns = (turns%4+4)%4;
    if (turns == 1) { *turned = 1; return a[3] > 0 ? "transpose=cclock_flip," : "transpose=clock,"; }
    if (turns == 3) { *turned = 1; return a[3] < 0 ? "transpose=clock_flip," : "transpose=cclock,"; }
    if (turns == 2) return a[0] < 0 ? (a[4] < 0 ? "hflip,vflip," : "hflip,") : (a[4] < 0 ? "vflip," : "");
    return a[4] < 0 ? "vflip," : "";
}

static int open_graph(Run *r, const AVFrame *frame) {
    AVRational tb = r->video->time_base;
    AVRational sar = frame->sample_aspect_ratio.num ? frame->sample_aspect_ratio : (AVRational){1,1};
    char args[240], chain[240];
    int turned;
    const char *rotation = orient(r->video, frame, &turned);
    if (!rotation) return AVERROR_INVALIDDATA;
    r->input_width = frame->width; r->input_height = frame->height; r->pixel_format = frame->format;
    snprintf(args, sizeof(args), "video_size=%dx%d:pix_fmt=%d:time_base=%d/%d:pixel_aspect=%d/%d",
             frame->width, frame->height, frame->format, tb.num, tb.den, sar.num, sar.den);
    if (r->score) snprintf(chain, sizeof(chain), "%sscale=512:512:force_original_aspect_ratio=decrease:flags=area,format=rgb24", rotation);
    else {
        int w = turned ? frame->height : frame->width, h = turned ? frame->width : frame->height;
        int longest = w > h ? w : h;
        int ow = longest <= 1920 ? w : (int)lround(w*1920./longest);
        int oh = longest <= 1920 ? h : (int)lround(h*1920./longest);
        snprintf(chain, sizeof(chain), "%sscale=%d:%d:flags=lanczos,format=yuvj420p",rotation,ow,oh);
    }
    r->graph = avfilter_graph_alloc();
    if (!r->graph) return AVERROR(ENOMEM);
    r->graph->nb_threads = 1;
    int rc = avfilter_graph_create_filter(&r->source,avfilter_get_by_name("buffer"),"source",args,NULL,r->graph);
    if (rc < 0) return rc;
    rc = avfilter_graph_create_filter(&r->sink,avfilter_get_by_name("buffersink"),"sink",NULL,NULL,r->graph);
    if (rc < 0) return rc;
    AVFilterInOut *out=avfilter_inout_alloc(), *in=avfilter_inout_alloc();
    if (!in || !out) { avfilter_inout_free(&in); avfilter_inout_free(&out); return AVERROR(ENOMEM); }
    out->name=av_strdup("in"); out->filter_ctx=r->source;
    in->name=av_strdup("out"); in->filter_ctx=r->sink;
    rc = avfilter_graph_parse_ptr(r->graph,chain,&in,&out,NULL);
    avfilter_inout_free(&in); avfilter_inout_free(&out);
    return rc < 0 ? rc : avfilter_graph_config(r->graph,NULL);
}

static int jpeg_emit(Run *r, AVFrame *f, int64_t ordinal) {
    if (!r->jpeg) {
        const AVCodec *codec=avcodec_find_encoder(AV_CODEC_ID_MJPEG);
        if (!codec || !(r->jpeg=avcodec_alloc_context3(codec))) return AVERROR(ENOMEM);
        r->jpeg->width=f->width; r->jpeg->height=f->height; r->jpeg->pix_fmt=f->format;
        r->jpeg->time_base=r->video->time_base;
        r->jpeg->color_range=AVCOL_RANGE_JPEG;
        r->jpeg->flags |= AV_CODEC_FLAG_QSCALE;
        r->jpeg->global_quality = 2 * FF_QP2LAMBDA;
        r->jpeg->thread_count=1;
        int rc=avcodec_open2(r->jpeg,codec,NULL); if (rc<0) return rc;
    }
    f->quality = 2*FF_QP2LAMBDA;
    int rc=avcodec_send_frame(r->jpeg,f);
    if(rc<0) return rc;
    rc=avcodec_receive_packet(r->jpeg,r->encoded);
    if(rc<0) return rc;
    AVRational tb = r->video->time_base;
    rc=r->receive(r->user,ordinal,f->pts,tb.num,tb.den,f->width,f->height,r->encoded->data,(size_t)r->encoded->size);
    av_packet_unref(r->encoded);
    return rc ? AVERROR_EXIT : 0;
}

static int frame(Run *r, AVFrame *f) {
    if (f->flags & AV_FRAME_FLAG_DISCARD) return 0;
    if (f->best_effort_timestamp == AV_NOPTS_VALUE) return AVERROR_INVALIDDATA;
    if (f->color_trc==AVCOL_TRC_SMPTE2084 || f->color_trc==AVCOL_TRC_ARIB_STD_B67) return AVERROR_PATCHWELCOME;
    if (!r->graph) { int rc=open_graph(r,f); if (rc<0) return rc; }
    if (f->width!=r->input_width || f->height!=r->input_height || f->format!=r->pixel_format) return AVERROR_INPUT_CHANGED;
    int64_t n=r->ordinal++;
    if (r->receive && (r->next>=r->count || r->selection[r->next]!=n)) return 0;
    f->pts=f->best_effort_timestamp;
    int rc=av_buffersrc_add_frame_flags(r->source,f,AV_BUFFERSRC_FLAG_KEEP_REF);
    if (rc<0) return rc;
    rc=av_buffersink_get_frame(r->sink,r->image);
    if (rc<0) return rc;
    if (r->score) {
        size_t amount=(size_t)r->image->width*r->image->height;
        if (r->image->width<3 || r->image->height<3 || amount>512*512) return AVERROR_INVALIDDATA;
        if (!r->workspace) {
            r->gray=malloc(amount); r->blurred=malloc(amount); r->horizontal=malloc(amount*sizeof(uint16_t));
            if (!r->gray || !r->blurred || !r->horizontal) return AVERROR(ENOMEM);
            r->workspace=amount;
        }
        if (r->workspace!=amount) return AVERROR_INPUT_CHANGED;
        AVRational tb=r->video->time_base;
        rc=r->score(r->user,n,r->image->pts,tb.num,tb.den,focus(r,r->image)) ? AVERROR_EXIT : 0;
    } else {
        rc=jpeg_emit(r,r->image,n);
        if (rc>=0) ++r->next;
    }
    av_frame_unref(r->image);
    return rc;
}

static int feed(Run *r, AVPacket *pkt) {
    int rc=avcodec_send_packet(r->decoder,pkt);
    if (rc<0) return rc;
    while ((rc=avcodec_receive_frame(r->decoder,r->decoded))>=0) {
        rc=frame(r,r->decoded);
        av_frame_unref(r->decoded);
        if (rc<0) return rc;
        if (r->receive && r->next==r->count) return 1;
    }
    return rc==AVERROR(EAGAIN) || rc==AVERROR_EOF ? 0 : rc;
}

static int decode(Run *r,const char *file) {
    AVDictionary *opts=NULL;
    av_dict_set(&opts,"protocol_whitelist","file",0);
    const AVInputFormat *mov=av_find_input_format("mov");
    int rc=avformat_open_input(&r->input,file,mov,&opts); av_dict_free(&opts);
    if (rc<0) return rc;
    if ((rc=avformat_find_stream_info(r->input,NULL))<0) return rc;
    for (unsigned i=0;i<r->input->nb_streams;++i) {
        AVStream *s=r->input->streams[i];
        if (s->codecpar->codec_type==AVMEDIA_TYPE_VIDEO) { r->video=s; break; }
    }
    if (!r->video || (r->video->disposition&AV_DISPOSITION_ATTACHED_PIC)) return AVERROR_STREAM_NOT_FOUND;
    const AVCodecParameters *p=r->video->codecpar;
    if (p->codec_id!=AV_CODEC_ID_H264 && p->codec_id!=AV_CODEC_ID_HEVC) return AVERROR_DECODER_NOT_FOUND;
    const AVCodec *c=avcodec_find_decoder(p->codec_id);
    if (!c || !(r->decoder=avcodec_alloc_context3(c))) return AVERROR(ENOMEM);
    if ((rc=avcodec_parameters_to_context(r->decoder,p))<0) return rc;
    r->decoder->pkt_timebase=r->video->time_base;
    r->decoder->thread_count=4;
    if ((rc=avcodec_open2(r->decoder,c,NULL))<0) return rc;
    r->packet=av_packet_alloc(); r->encoded=av_packet_alloc(); r->decoded=av_frame_alloc(); r->image=av_frame_alloc();
    if (!r->packet || !r->encoded || !r->decoded || !r->image) return AVERROR(ENOMEM);
    while ((rc=av_read_frame(r->input,r->packet))>=0) {
        if (r->packet->stream_index==r->video->index) rc=feed(r,r->packet);
        av_packet_unref(r->packet);
        if (rc<0) return rc;
        if (rc==1) break;
    }
    if (rc==AVERROR_EOF) rc=feed(r,NULL);
    if (rc<0) return rc;
    if (r->receive && r->next!=r->count) return AVERROR_INVALIDDATA;
    return r->ordinal ? 0 : AVERROR_INVALIDDATA;
}

static int run(Run *r,const char *file,char *error,size_t len) {
    int rc=file && file[0]=='/' ? decode(r,file) : AVERROR(EINVAL);
    av_frame_free(&r->image); av_frame_free(&r->decoded);
    av_packet_free(&r->encoded); av_packet_free(&r->packet);
    avfilter_graph_free(&r->graph);
    avcodec_free_context(&r->jpeg); avcodec_free_context(&r->decoder);
    avformat_close_input(&r->input);
    free(r->gray); free(r->blurred); free(r->horizontal);
    if(rc<0 && error && len) av_strerror(rc,error,len);
    return rc;
}

int sc_score_video(const char *file,sc_frame_score_cb cb,void *user,char *error,size_t len) {
    if (!cb) return AVERROR(EINVAL);
    Run r={.score=cb,.user=user}; return run(&r,file,error,len);
}

int sc_export_video(const char *file,const int64_t *selection,size_t count,sc_frame_jpeg_cb cb,void *user,char *error,size_t len) {
    if (!cb || !selection || !count || selection[0]<0) return AVERROR(EINVAL);
    for (size_t i=1;i<count;i++) if (selection[i]<=selection[i-1]) return AVERROR(EINVAL);
    Run r={.selection=selection,.count=count,.receive=cb,.user=user}; return run(&r,file,error,len);
}
