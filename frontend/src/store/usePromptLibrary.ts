import { useCallback, useEffect, useRef, useState } from "react";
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
    // Normalize whatever is stored: entries may lack ids (React keys and
    // remove() need them), repeat texts/ids, or exceed the cap.
    const seenText = new Set<string>();
    const seenIds = new Set<string>();
    const out: SavedPrompt[] = [];
    for (const p of list as Array<Partial<SavedPrompt>>) {
      if (!p || typeof p.text !== "string" || !p.text.trim()) continue;
      if (seenText.has(p.text)) continue;
      seenText.add(p.text);
      let id = typeof p.id === "string" && p.id ? p.id : "";
      if (!id || seenIds.has(id)) id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
      seenIds.add(id);
      out.push({ id, text: p.text, createdAt: typeof p.createdAt === "number" ? p.createdAt : 0 });
      if (out.length >= MAX_PROMPTS) break;
    }
    return out;
  } catch {
    return [];
  }
}

export function usePromptLibrary(message?: MessageInstance) {
  const [prompts, setPrompts] = useState(loadPromptLibrary);
  const promptsRef = useRef(prompts);
  useEffect(() => { promptsRef.current = prompts; }, [prompts]);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(prompts));
    } catch { /* storage full/blocked — the list still works this session */ }
  }, [prompts]);

  // Commit through the ref synchronously: the effect sync alone lags a
  // render, so back-to-back actions in one tick (save twice, save after
  // remove) would otherwise decide against a stale list.
  const commit = useCallback((next: SavedPrompt[]) => {
    promptsRef.current = next;
    setPrompts(next);
  }, []);

  // Another tab changed the library: adopt its list instead of clobbering
  // it with this tab's next write. (storage events fire only in other tabs.)
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY) commit(loadPromptLibrary());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [commit]);

  const save = useCallback((text: string) => {
    const clean = (text || "").trim();
    if (!clean) return false;
    if (promptsRef.current.some((p) => p.text === clean)) {
      message?.info?.("Already in your saved prompts");
      return false;
    }
    const entry: SavedPrompt = {
      id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
      text: clean,
      createdAt: Date.now(),
    };
    commit([entry, ...promptsRef.current.filter((p) => p.text !== clean)].slice(0, MAX_PROMPTS));
    message?.success?.("Prompt saved");
    return true;
  }, [message, commit]);

  const remove = useCallback((id: string) => {
    commit(promptsRef.current.filter((p) => p.id !== id));
  }, [commit]);

  const clear = useCallback(() => {
    commit([]);
    message?.success?.("Saved prompts cleared");
  }, [message, commit]);

  return { prompts, save, remove, clear };
}
