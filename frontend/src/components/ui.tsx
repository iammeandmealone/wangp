import React, { useEffect, useRef, useState } from "react";
import { Button, Empty, Input, Select, Tag, message } from "antd";
import { CopyOutlined } from "@ant-design/icons";
import { Clapperboard } from "lucide-react";

/**
 * Shared studio UI primitives — the single source of truth for job modes,
 * job statuses, copy-to-clipboard behavior, and empty states, so Jobs,
 * Gallery, and Create render (and label) the same things the same way.
 */

/** Video generation modes (the studio is video-only). */
export const MODE_OPTIONS = [
  { label: "Text → Video", value: "text_to_video" },
  { label: "Image → Video", value: "image_to_video" },
  { label: "Recreate", value: "video_recreate" },
];

/** MODE_OPTIONS plus the "All modes" filter entry, for toolbar selects. */
export const MODE_FILTER_OPTIONS = [{ value: "all", label: "All modes" }, ...MODE_OPTIONS];

export const MODE_LABELS: Record<string, string> = {
  text_to_video: "Text → Video",
  image_to_video: "Image → Video",
  video_recreate: "Recreate",
};

/** Human label for a mode id; unknown ids pass through, empty → "Unknown mode". */
export function modeLabel(mode?: string | null): string {
  if (!mode) return "Unknown mode";
  return MODE_LABELS[mode] || mode;
}

/** Output filename is a playable video (vs. poster/metadata sidecar files). */
export const VIDEO_FILE_RE = /\.(mp4|webm|mov)$/i;

/**
 * UI job statuses (the API boundary normalizes the worker's `succeeded` to
 * `completed`). One list drives both the status tag and the Jobs filter.
 */
export const JOB_STATUS_OPTIONS = [
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

const STATUS_META: Record<string, { color: string; label: string }> = {
  queued: { color: "default", label: "Queued" },
  running: { color: "processing", label: "Running" },
  completed: { color: "success", label: "Completed" },
  failed: { color: "error", label: "Failed" },
  cancelled: { color: "warning", label: "Cancelled" },
};

/**
 * Status pill for a job. Accepts the normalized UI statuses and, defensively,
 * the worker's raw `succeeded`; unknown statuses render as a plain tag with
 * the raw text so nothing ever shows up blank.
 */
export function JobStatusTag({ status }: { status?: string | null }) {
  const raw = String(status ?? "").trim().toLowerCase();
  const key = raw === "succeeded" ? "completed" : raw;
  const meta = STATUS_META[key];
  if (meta) {
    return (
      <Tag color={meta.color} bordered={false}>
        <span
          className={`status-dot${key === "running" ? " status-dot-pulse" : ""}`}
          aria-hidden
        />
        {meta.label}
      </Tag>
    );
  }
  return <Tag bordered={false}>{status || "Unknown"}</Tag>;
}

/**
 * Copy-to-clipboard button with real feedback: clipboard access can be
 * denied (or unavailable in insecure contexts), so failures surface an error
 * message instead of silently doing nothing. Disabled when there is no text.
 */
export function CopyButton({
  text,
  label = "Copy",
  successText = "Copied",
  size = "small",
  type,
  disabled = false,
  iconOnly = false,
}: {
  text: string;
  /** Button caption; with `iconOnly`, it becomes the aria-label/tooltip. */
  label?: string;
  successText?: string;
  size?: "small" | "middle" | "large";
  type?: "default" | "primary" | "dashed" | "link" | "text";
  disabled?: boolean;
  /** Render just the copy icon (e.g. an Input addon); label names the action. */
  iconOnly?: boolean;
}) {
  const handleCopy = async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard API unavailable");
      await navigator.clipboard.writeText(text);
      message.success(successText);
    } catch {
      message.error("Couldn't copy — clipboard access was blocked by the browser.");
    }
  };
  return (
    <Button
      size={size}
      type={type}
      icon={<CopyOutlined />}
      disabled={disabled || !text}
      aria-label={iconOnly ? label : undefined}
      title={iconOnly ? label : undefined}
      onClick={() => void handleCopy()}
    >
      {iconOnly ? null : label}
    </Button>
  );
}

/** Mode filter dropdown (Jobs/Gallery toolbars): shared options + width. */
export function ModeFilterSelect({
  value,
  onChange,
  width = 150,
}: {
  value: string;
  onChange: (value: string) => void;
  width?: number;
}) {
  return (
    <Select
      value={value}
      onChange={(v: string) => onChange(v)}
      style={{ width }}
      options={MODE_FILTER_OPTIONS}
      aria-label="Filter by mode"
    />
  );
}

/** Prompt search field (Jobs/Gallery toolbars): identical behavior/look. */
export function PromptSearchInput({
  value,
  onChange,
  width = 220,
}: {
  value: string;
  onChange: (value: string) => void;
  width?: number;
}) {
  return (
    <Input.Search
      allowClear
      placeholder="Search prompts…"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      style={{ width }}
      aria-label="Search prompts"
    />
  );
}

/**
 * View state persisted for the browser session. Jobs/Gallery unmount on
 * navigation; losing your search and filters on every round-trip is pure
 * friction. Session storage survives navigation and reload, dies with the
 * tab, and never leaves the browser. Values equal to the initial default
 * clear the stored key instead of lingering.
 */
export function useSessionState(key: string, initial: string): [string, (v: string) => void] {
  const [value, setValue] = useState<string>(() => {
    try {
      return sessionStorage.getItem(key) ?? initial;
    } catch {
      return initial;
    }
  });
  const set = (v: string) => {
    setValue(v);
    try {
      if (v === initial) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, v);
    } catch { /* storage unavailable (private mode): state still works */ }
  };
  return [value, set];
}

/**
 * Video preview that only loads its source as it approaches the viewport.
 * Jobs/Gallery can list ~200 videos; mounting every one with
 * preload="metadata" fires hundreds of media fetches for cards nobody
 * scrolls to. Once in view it stays loaded (no reload flicker on scroll-up).
 */
export function LazyVideo({
  src,
  className,
  poster,
}: {
  src: string;
  className?: string;
  poster?: string;
}) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [inView, setInView] = useState(false);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || inView) return undefined;
    if (typeof IntersectionObserver === "undefined") {
      setInView(true);  // no observer support: behave like a plain video
      return undefined;
    }
    const obs = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setInView(true);
          obs.disconnect();
        }
      },
      { rootMargin: "240px" },
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, [inView]);
  return (
    <div ref={wrapRef}>
      <video
        src={inView ? src : undefined}
        poster={poster}
        controls
        preload="metadata"
        className={className}
      />
    </div>
  );
}

/** Consistent empty state: branded gradient illustration (per-view glyph
 * via `icon`), optional action(s) as children. */
export function EmptyState({
  description,
  icon,
  children,
}: {
  description: string;
  icon?: React.ReactNode;
  children?: React.ReactNode;
}) {
  return (
    <Empty
      description={description}
      style={{ padding: "48px 0" }}
      image={<div className="empty-illo">{icon ?? <Clapperboard size={32} />}</div>}
    >
      {children}
    </Empty>
  );
}

/** Shimmer placeholder cards while a list loads — same geometry as the
 * real job/gallery cards, so the layout doesn't jump when data lands. */
export function SkeletonCards({
  count = 4,
  media = false,
}: {
  count?: number;
  media?: boolean;
}) {
  return (
    <div className="skeleton-grid" aria-hidden="true">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="skeleton-card">
          {media ? <div className="skeleton-media" /> : null}
          <div className="skeleton-line skeleton-line-title" />
          <div className="skeleton-line" />
          <div className="skeleton-line skeleton-line-short" />
        </div>
      ))}
    </div>
  );
}
