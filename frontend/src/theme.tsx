import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { Moon, Sun } from "lucide-react";

/**
 * Light/dark studio theme mode: one context owns the choice (persisted to
 * localStorage, defaulting to the OS preference), mirrors it onto
 * <html data-theme> for the CSS-variable layer in index.css, and hands the
 * mode to main.tsx so AntD tokens follow. The toggle lives in the App
 * topbar (ThemeToggle below).
 */
export type StudioThemeMode = "light" | "dark";

const STORAGE_KEY = "antwan-theme";

interface StudioThemeValue {
  mode: StudioThemeMode;
  toggle: () => void;
}

const StudioThemeContext = createContext<StudioThemeValue>({
  mode: "light",
  toggle: () => {},
});

function initialMode(): StudioThemeMode {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // storage unavailable (private mode): fall through to the OS preference
  }
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [mode, setMode] = useState<StudioThemeMode>(initialMode);

  useEffect(() => {
    document.documentElement.dataset.theme = mode;
    try {
      localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // persistence is best-effort; the in-memory mode still applies
    }
  }, [mode]);

  const value = useMemo<StudioThemeValue>(
    () => ({
      mode,
      toggle: () => setMode((m) => (m === "dark" ? "light" : "dark")),
    }),
    [mode],
  );

  return <StudioThemeContext.Provider value={value}>{children}</StudioThemeContext.Provider>;
}

export function useStudioTheme(): StudioThemeValue {
  return useContext(StudioThemeContext);
}

/** Topbar pill that flips light/dark; icon + label follow the CURRENT mode. */
export function ThemeToggle() {
  const { mode, toggle } = useStudioTheme();
  const dark = mode === "dark";
  const onToggle = useCallback(() => toggle(), [toggle]);
  return (
    <button
      type="button"
      className="studio-copilot-toggle"
      onClick={onToggle}
      aria-label={dark ? "Switch to light mode" : "Switch to dark mode"}
      title={dark ? "Switch to light mode" : "Switch to dark mode"}
    >
      {dark ? <Sun size={14} /> : <Moon size={14} />}
      <span>{dark ? "Light" : "Dark"}</span>
    </button>
  );
}
