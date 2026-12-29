export type AuthSession = {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: { id: string; email: string };
};

const storageKey = "mj-autoposter-session";

export function getStoredSession(): AuthSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(storageKey);
    return raw ? JSON.parse(raw) as AuthSession : null;
  } catch {
    return null;
  }
}

export function saveStoredSession(session: AuthSession): void {
  window.localStorage.setItem(storageKey, JSON.stringify(session));
}

export function clearStoredSession(): void {
  window.localStorage.removeItem(storageKey);
}