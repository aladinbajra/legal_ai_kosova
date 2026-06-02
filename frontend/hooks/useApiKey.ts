"use client";

import { useCallback, useEffect, useState } from "react";

const SESSION_KEY = "legal_ai_api_key";

export interface UseApiKeyReturn {
  apiKey:    string | null;
  isSet:     boolean;
  setApiKey: (key: string) => void;
  clearKey:  () => void;
}

/**
 * Manages the X-API-Key in sessionStorage.
 * Session storage is cleared when the tab closes — more secure than localStorage
 * for sensitive API credentials.
 */
export function useApiKey(): UseApiKeyReturn {
  const [apiKey, setApiKeyState] = useState<string | null>(null);

  // Hydrate from sessionStorage on mount (SSR-safe)
  useEffect(() => {
    const stored = sessionStorage.getItem(SESSION_KEY);
    if (stored) setApiKeyState(stored);
  }, []);

  const setApiKey = useCallback((key: string) => {
    const trimmed = key.trim();
    if (trimmed) {
      sessionStorage.setItem(SESSION_KEY, trimmed);
      setApiKeyState(trimmed);
    }
  }, []);

  const clearKey = useCallback(() => {
    sessionStorage.removeItem(SESSION_KEY);
    setApiKeyState(null);
  }, []);

  return {
    apiKey,
    isSet:  Boolean(apiKey),
    setApiKey,
    clearKey,
  };
}
