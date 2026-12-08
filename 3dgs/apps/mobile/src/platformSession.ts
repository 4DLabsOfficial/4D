import type { Session } from "./types";

export function platformSessionForStorage(session: Session): Session {
  // Keep platform data only, including when migrating older saved sessions.
  const { platformBaseUrl, token, refreshToken, username, platformApiMode, customerId,
    canUpdateFiles, canDeleteFiles } = session;
  return { platformBaseUrl, token, refreshToken, username, platformApiMode, customerId,
    canUpdateFiles, canDeleteFiles };
}
