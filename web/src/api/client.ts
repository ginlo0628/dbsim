/* The one fetch wrapper every API call goes through.
 *
 * Adds the session token, turns non-2xx into ApiError with the backend's
 * Chinese `detail`, and on 401 forgets the token and tells the AuthProvider
 * (through a window event) so the app can send the user to /login — nothing
 * else in the tree has to know about sessions.
 */

const TOKEN_KEY = "ds.token";

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(t: string | null): void {
  try {
    if (t) localStorage.setItem(TOKEN_KEY, t);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage blocked: the cookie the backend set still carries the session */
  }
}

export const UNAUTHORIZED_EVENT = "ds:unauthorized";

export class ApiError extends Error {
  readonly status: number;
  readonly path: string;
  constructor(status: number, message: string, path: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.path = path;
  }
}

export function isAbort(e: unknown): boolean {
  return e instanceof DOMException && e.name === "AbortError";
}

export function qs(params: object): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params as Record<string, unknown>)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, typeof v === "boolean" ? (v ? "true" : "false") : String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** Set by the i18n layer so backend messages and labels come back in the UI language. */
let acceptLanguage = "en";
export function setAcceptLanguage(tag: string): void {
  acceptLanguage = tag;
}

/** `contentType` is the body's type: JSON for every call except raw uploads (postRaw). */
export async function request<T>(path: string, init: RequestInit = {}, signal?: AbortSignal, contentType = "application/json"): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", "Accept-Language": acceptLanguage };
  if (init.body !== undefined) headers["Content-Type"] = contentType;
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(path, { ...init, headers, signal, credentials: "same-origin" });
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const j = (await res.json()) as { detail?: unknown; error?: unknown };
      const d = j.detail ?? j.error;
      if (typeof d === "string") detail = d;
      else if (d !== undefined) detail = JSON.stringify(d);
    } catch {
      /* body was not JSON; keep the status text */
    }
    if (res.status === 401 && !path.endsWith("/api/login")) {
      setToken(null);
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
    }
    throw new ApiError(res.status, detail, path);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  return request<T>(path, {}, signal);
}

export function post<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  return request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) }, signal);
}

/** POST raw bytes (a file) instead of JSON — §77.3 import takes the file as the body, not multipart.
 *  Token, Accept-Language and the 401 handling are the same as every other call. */
export function postRaw<T>(path: string, body: Blob | ArrayBuffer, signal?: AbortSignal): Promise<T> {
  return request<T>(path, { method: "POST", body }, signal, "application/octet-stream");
}

export function put<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, { method: "PUT", body: JSON.stringify(body) });
}

export function patch<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, { method: "PATCH", body: JSON.stringify(body) });
}

export function del<T>(path: string): Promise<T> {
  return request<T>(path, { method: "DELETE" });
}

/** What to show a user when a call failed (callers pass a translated fallback). */
export function errorText(e: unknown, fallback = "Something went wrong. Please try again."): string {
  if (e instanceof ApiError) return e.message || fallback;
  if (e instanceof Error) return e.message || fallback;
  return fallback;
}
