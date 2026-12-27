/**
 * Where a call goes: the loopback API from the server, the same-origin Next
 * proxy from the browser.
 *
 * On its own so the client libraries can be loaded by the plain Node tests,
 * which cannot read `api.ts`.
 */
export const API = process.env.JOBRUNNER_API ?? "http://127.0.0.1:8000";

export function apiUrl(path: string): string {
  return `${typeof window === "undefined" ? API : "/api"}${path}`;
}
