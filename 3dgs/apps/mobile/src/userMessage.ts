/** A legacy platform may still return localized text. Keep App chrome in English. */
export function englishUserMessage(error: unknown): string {
  const value = error instanceof Error ? error.message : String(error);
  return value.trim() && !/\p{Script=Han}/u.test(value) ? value : "The request could not be completed. Please try again.";
}
