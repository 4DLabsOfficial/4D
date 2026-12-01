import type { CapacitorConfig } from "@capacitor/cli";

const externalServerUrl = process.env.CAPACITOR_SERVER_URL?.trim();
const recaptureTest = process.env.SPLAT_RECAPTURE_TEST_APP === "1";
const roomGuideTest = process.env.SPLAT_ROOM_GUIDE_TEST_APP === "1";

const config: CapacitorConfig = {
  appId: roomGuideTest ? "com.guanzhen.splatcapture.cloud.roomguide.offline" : recaptureTest ? "com.guanzhen.splatcapture.cloud.recapture" : "com.guanzhen.splatcapture.cloud",
  appName: roomGuideTest ? "SplatCapture Offline pilot." : recaptureTest ? "SplatCapture A complementary test." : "SplatCapture Cloud",
  webDir: recaptureTest ? "dist-recapture" : "dist",
  server: externalServerUrl
    ? {
        androidScheme: "https",
        url: externalServerUrl,
        cleartext: externalServerUrl.startsWith("http://"),
      }
    : { androidScheme: "https" },
  plugins: {
    // Platform CORS currently permits only its hosted web origin. Native HTTP
    // keeps Android API calls outside the WebView CORS boundary; large guided
    // captures still use the streaming multipart implementation in the native
    // GuidedCapture plugin rather than crossing the JavaScript bridge.
    CapacitorHttp: {
      enabled: true,
    },
  },
};

export default config;
