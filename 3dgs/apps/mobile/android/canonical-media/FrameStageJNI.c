#include "CanonicalMediaKit.h"
#include <jni.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    JNIEnv *env;
    jobject observer;
    jmethodID frame;
} Bridge;

static char *copy_path(JNIEnv *env, jbyteArray path) {
    if (!path) return NULL;
    jsize size = (*env)->GetArrayLength(env, path);
    if (size <= 0 || size > 4096) return NULL;
    char *result = malloc((size_t)size + 1);
    if (!result) return NULL;
    (*env)->GetByteArrayRegion(env, path, 0, size, (jbyte *)result);
    if ((*env)->ExceptionCheck(env) || memchr(result, '\0', (size_t)size)) {
        free(result);
        return NULL;
    }
    result[size] = '\0';
    return result;
}

static jstring error(JNIEnv *env, const char *message) {
    return (*env)->ExceptionCheck(env) ? NULL : (*env)->NewStringUTF(env, message);
}

static jmethodID find_callback(JNIEnv *env, jobject observer, const char *signature) {
    jclass type = (*env)->GetObjectClass(env, observer);
    if (!type) return NULL;
    jmethodID frame = (*env)->GetMethodID(env, type, "onFrame", signature);
    (*env)->DeleteLocalRef(env, type);
    return frame;
}

static int score_frame(void *opaque, int64_t ordinal, int64_t pts, int num, int den, double score) {
    Bridge *bridge = opaque;
    JNIEnv *env = bridge->env;
    jboolean next = (*env)->CallBooleanMethod(env, bridge->observer, bridge->frame,
        (jlong)ordinal, (jlong)pts, (jint)num, (jint)den, (jdouble)score);
    return (*env)->ExceptionCheck(env) || !next;
}

static int export_frame(void *opaque, int64_t ordinal, int64_t pts, int num, int den, int width, int height,
                        const uint8_t *data, size_t size) {
    Bridge *bridge = opaque;
    JNIEnv *env = bridge->env;
    if (!data || !size || size > 64u * 1024u * 1024u) return 1;
    jbyteArray jpeg = (*env)->NewByteArray(env, (jsize)size);
    if (!jpeg) return 1;
    (*env)->SetByteArrayRegion(env, jpeg, 0, (jsize)size, (const jbyte *)data);
    jboolean next = JNI_FALSE;
    if (!(*env)->ExceptionCheck(env)) next = (*env)->CallBooleanMethod(env, bridge->observer, bridge->frame,
        (jlong)ordinal, (jlong)pts, (jint)num, (jint)den, (jint)width, (jint)height, jpeg);
    (*env)->DeleteLocalRef(env, jpeg);
    return (*env)->ExceptionCheck(env) || !next;
}

JNIEXPORT jstring JNICALL Java_com_guanzhen_splatcapture_NativeVideoFrameStage_nativeScore(
        JNIEnv *env, jclass type, jbyteArray source, jobject observer) {
    (void)type;
    Bridge bridge = {env, observer, find_callback(env, observer, "(JJIID)Z")};
    if (!bridge.frame) return error(env, "Missing score observer");
    char *path = copy_path(env, source);
    if (!path) return error(env, "Invalid source path");
    char message[160] = "Decode failed";
    int status = sc_score_video(path, score_frame, &bridge, message, sizeof(message));
    free(path);
    return status == 0 ? NULL : error(env, message);
}

JNIEXPORT jstring JNICALL Java_com_guanzhen_splatcapture_NativeVideoFrameStage_nativeExport(
        JNIEnv *env, jclass type, jbyteArray source, jlongArray picks, jobject observer) {
    (void)type;
    Bridge bridge = {env, observer, find_callback(env, observer, "(JJIIII[B)Z")};
    if (!bridge.frame) return error(env, "Missing export observer");
    jsize count = (*env)->GetArrayLength(env, picks);
    if (count <= 0 || count > 1200) return error(env, "Invalid selected frame count");
    jlong ids[1200];
    int64_t indices[1200];
    (*env)->GetLongArrayRegion(env, picks, 0, count, ids);
    if ((*env)->ExceptionCheck(env)) return NULL;
    for (jsize i = 0; i < count; ++i) indices[i] = (int64_t)ids[i];
    char *path = copy_path(env, source);
    if (!path) return error(env, "Invalid source path");
    char message[160] = "Export failed";
    int status = sc_export_video(path, indices, (size_t)count, export_frame, &bridge, message, sizeof(message));
    free(path);
    return status == 0 ? NULL : error(env, message);
}

JNIEXPORT jstring JNICALL Java_com_guanzhen_splatcapture_NativeVideoFrameStage_nativeVersion(JNIEnv *env, jclass type) {
    (void)type;
    return (*env)->NewStringUTF(env, sc_media_version());
}
