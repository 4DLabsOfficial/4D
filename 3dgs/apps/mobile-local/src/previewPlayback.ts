import { Capacitor, registerPlugin } from "@capacitor/core";

import { requestArtifactUrl } from "./api";
import type { Session } from "./types";

interface PreviewCachePlugin {
  prepare(options: { url: string; cacheKey: string }): Promise<{ path: string }>;
}

const NativePreviewCache = registerPlugin<PreviewCachePlugin>("PreviewCache");

export async function requestPreviewPlaybackUrl(
  session: Session,
  artifactId: string,
): Promise<string> {
  const signedUrl = await requestArtifactUrl(session, artifactId);
  if (!Capacitor.isNativePlatform() || !Capacitor.isPluginAvailable("PreviewCache")) {
    return signedUrl;
  }
  const result = await NativePreviewCache.prepare({ url: signedUrl, cacheKey: artifactId });
  return Capacitor.convertFileSrc(result.path);
}
