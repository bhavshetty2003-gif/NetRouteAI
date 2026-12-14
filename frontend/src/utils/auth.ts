
import { API_BASE } from "./config";

const TOKEN_KEY = "netrouteai_session_token";

export interface AuthUser {
  id: number;
  name: string;
  age: number;
  email: string;
  mobile: string;
  created_at: string;
  has_password: boolean;
  has_google: boolean;
}

export interface AuthConfig {
  google_enabled: boolean;
  google_client_id: string;
}

export class AuthError extends Error {
  field: string | null;
  status: number;

  constructor(message: string, field: string | null = null, status = 0) {
    super(message);
    this.name = "AuthError";
    this.field = field;
    this.status = status;
  }
}


export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
  }
}


async function authFetch<T>(
  path: string,
  init: RequestInit = {},
  action = "Request",
): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) headers.set("Content-Type", "application/json");

  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch {
    throw new AuthError(
      API_BASE
        ? "Could not reach the NetRouteAI server. Is the backend running on port 8000?"
        : "Could not reach the NetRouteAI server.",
    );
  }

  if (response.status === 204) return undefined as T;

  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
  }

  if (!response.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    let message = `${action} failed (${response.status})`;
    let field: string | null = null;

    if (typeof detail === "string") {
      message = detail;
    } else if (detail && typeof detail === "object") {
      const record = detail as { message?: string; field?: string | null };
      if (record.message) message = record.message;
      if (record.field) field = record.field;
    } else if (typeof (body as { detail?: string })?.detail === "string") {
      message = (body as { detail: string }).detail;
    }

    throw new AuthError(message, field, response.status);
  }

  return body as T;
}


export async function fetchAuthConfig(): Promise<AuthConfig> {
  try {
    return await authFetch<AuthConfig>("/api/auth/config", {}, "Loading sign-in options");
  } catch {
    return { google_enabled: false, google_client_id: "" };
  }
}

export async function registerUser(input: {
  name: string;
  age: number;
  email: string;
  password: string;
  confirm_password: string;
  mobile: string;
}): Promise<{ user: AuthUser; token: string }> {
  const result = await authFetch<{ user: AuthUser; token: string }>(
    "/api/auth/register",
    { method: "POST", body: JSON.stringify(input) },
    "Registration",
  );
  setToken(result.token);
  return result;
}

export async function loginUser(
  email: string,
  password: string,
): Promise<{ user: AuthUser; token: string }> {
  const result = await authFetch<{ user: AuthUser; token: string }>(
    "/api/auth/login",
    { method: "POST", body: JSON.stringify({ email, password }) },
    "Sign in",
  );
  setToken(result.token);
  return result;
}

export async function logoutUser(): Promise<void> {
  try {
    await authFetch("/api/auth/logout", { method: "POST" }, "Sign out");
  } finally {
    setToken(null);
  }
}

export async function fetchCurrentUser(): Promise<AuthUser | null> {
  try {
    const result = await authFetch<{ user: AuthUser }>("/api/auth/me", {}, "Loading your profile");
    return result.user;
  } catch (error) {
    if (error instanceof AuthError && error.status === 401) {
      setToken(null);
      return null;
    }
    throw error;
  }
}

export async function updateProfile(input: {
  name?: string;
  age?: number;
  mobile?: string;
}): Promise<AuthUser> {
  const result = await authFetch<{ user: AuthUser }>(
    "/api/auth/me",
    { method: "PATCH", body: JSON.stringify(input) },
    "Saving your details",
  );
  return result.user;
}

export async function requestPasswordReset(email: string): Promise<{
  sent: boolean;
  delivery: string;
  code?: string;
  expires_at?: string;
  note?: string;
  expires_in_minutes: number;
}> {
  return authFetch("/api/auth/forgot-password", {
    method: "POST",
    body: JSON.stringify({ email }),
  }, "Password reset");
}

export async function resetPassword(input: {
  email: string;
  code: string;
  password: string;
  confirm_password: string;
}): Promise<void> {
  await authFetch("/api/auth/reset-password", {
    method: "POST",
    body: JSON.stringify(input),
  }, "Password reset");
}

export async function signInWithGoogle(credential: string): Promise<
  | { status: "signed_in"; user: AuthUser; token: string }
  | { status: "needs_profile"; pending_token: string; email: string; name: string }
> {
  return authFetch("/api/auth/google", {
    method: "POST",
    body: JSON.stringify({ credential }),
  }, "Google sign-in");
}

export async function completeGoogleRegistration(input: {
  pending_token: string;
  age: number;
  mobile: string;
  name?: string;
}): Promise<{ user: AuthUser; token: string }> {
  const result = await authFetch<{ user: AuthUser; token: string }>(
    "/api/auth/google/complete",
    { method: "POST", body: JSON.stringify(input) },
    "Google registration",
  );
  setToken(result.token);
  return result;
}