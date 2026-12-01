import type { CapacitorConfig } from "@capacitor/cli";

const externalServerUrl = process.env.CAPACITOR_SERVER_URL?.trim();

const config: CapacitorConfig = {
  appId: "com.guanzhen.splatcapture.local",
  appName: "SplatCapture Local",
  webDir: "dist",
  server: externalServerUrl
    ? {
        androidScheme: "http",
        url: externalServerUrl,
        cleartext: externalServerUrl.startsWith("http://"),
      }
    // The local A100 ingress is HTTP. Serving the bundled page from the same
    // scheme lets tus-js-client stream gallery videos without mixed-content
    // blocking. JSON API calls use CapacitorHttp explicitly in api.ts.
    : { androidScheme: "http" },
};

export default config;
