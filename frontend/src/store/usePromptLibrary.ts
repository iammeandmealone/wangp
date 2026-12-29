import { useCallback, useEffect, useState } from "react";
import type { MessageInstance } from "antd/es/message/interface";

export interface SavedPrompt {
  id: string;
  text: string;
  createdAt: number;
}

/**
 * Saved prompts, per browser (like the access key / instance). Kept local so
 * a studio restart never loses the phrases you iterate on; 50 most recent.
 */
const STORAGE_KEY = "antwan.promptLibrary";
const MAX_PROMPTS = 50;

export function loadPromptLibrary(): SavedPrompt[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const list: unknown = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(list)) return [];
    return (list as SavedPrompt[]).filter((p) => p && typeof p.text === "string" && p.text.trim());
  } catch {
    return [];
  }
}

export function usePromptLibrary(message?: MessageInstance) {
  const [prompts, setPrompts] = useState(loadPromptLibrary);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(prompts));
    } catch { /* storage full/blocked — the list still works this session */ }
  }, [prompts]);

  const save = useCallback((text: string) => {
    const clean = (text || "").trim();
    if (!clean) return false;
    let added = false;
    setPrompts((prev) => {
      if (prev.some((p) => p.text === clean)) return prev;
      added = true;
      const entry = {
        id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
        text: clean,
        createdAt: Date.now(),
      };
      return [entry, ...prev].slice(0, MAX_PROMPTS);
    });
    if (added) message?.success?.("Prompt saved");
    return added;
  }, [message]);

  const remove = useCallback((id: string) => {
    setPrompts((prev) => prev.filter((p) => p.id !== id));
  }, []);

  const clear = useCallback(() => {
    setPrompts([]);
    message?.success?.("Saved prompts cleared");
  }, [message]);

  return { prompts, save, remove, clear };
}
