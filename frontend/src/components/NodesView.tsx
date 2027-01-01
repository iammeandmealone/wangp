import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { App as AntApp, Button, Drawer, Input, InputNumber, Popconfirm, Select, Space, Switch, Typography } from "antd";
import { motion, Reorder, useDragControls } from "framer-motion";
import { ArrowDown, ArrowUp, GripVertical, Play, Plus, Save, Trash2 } from "lucide-react";
import { ApiError, api } from "../api";
import { EmptyState } from "./ui";
import type { NodeBlock, NodeBlockSpec, NodeCheck, NodeGraph, NodeKinds, NodeParamSpec, NodeRun } from "../types";

type Block = NodeBlock & { id: string };
type Stack = { head: Block | null; middle: Block[]; tail: Block | null };

const errText = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** Cron presets for scheduled runs; "__custom__" reveals a free-text cron input. */
const SCHEDULE_PRESETS = [
  { value: "", label: "No schedule" },
  { value: "0 9 * * *", label: "Daily at 09:00" },
  { value: "0 9 * * 1-5", label: "Weekdays at 09:00" },
  { value: "0 * * * *", label: "Hourly" },
  { value: "*/15 * * * *", label: "Every 15 minutes" },
  { value: "__custom__", label: "Custom cron…" },
];

/**
 * Antwan Nodes — a Scratch-style block editor for video pipelines.
 *
 * The flow is a vertical stack: "When started" first, "Finish" last, and the
 * blocks in between can be dragged by their grip. A dragged block lifts, the
 * others flow aside, and it snaps into the slot under your finger. Every
 * change is validated live; Run needs a valid stack (backend/app/nodes.py).
 */

const CATEGORY_LABEL: Record<string, string> = { events: "Events", input: "Input", make: "Make", edit: "Edit" };
const MAX_BLOCKS = 20;

let uidCounter = 0;
function newId(): string {
  uidCounter += 1;
  return `b${Date.now().toString(36)}${uidCounter.toString(36)}${Math.random().toString(36).slice(2, 5)}`;
}

function defaultParams(spec: NodeBlockSpec): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const p of spec.params) {
    if (p.default !== undefined) out[p.name] = p.default;
    else out[p.name] = p.type === "text" ? "" : undefined;
  }
  return out;
}

function makeBlock(kind: string, spec: NodeBlockSpec, params?: Record<string, unknown>): Block {
  return { id: newId(), kind, params: params || defaultParams(spec) };
}

function starterStack(kinds: NodeKinds): Block[] {
  const get = (k: string): NodeBlockSpec => kinds[k] || { label: k, category: "", color: "", params: [] };
  return [
    makeBlock("start", get("start"), {}),
    makeBlock("prompt", get("prompt"), { text: "" }),
    makeBlock("generate", get("generate"), { length: 49, resolution: "832x480" }),
    makeBlock("output", get("output"), {}),
  ];
}

/** Blocks from the server, made safe to render/reorder: unique ids
 *  (duplicates would confuse the drag list) and a plain params object. */
function normalizeLoadedBlocks(raw: unknown): Block[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  return raw
    .filter((b): b is Record<string, unknown> => typeof b === "object" && b !== null)
    .map((b) => {
      const givenId = typeof b.id === "string" && b.id ? b.id : "";
      const id = givenId && !seen.has(givenId) ? givenId : newId();
      seen.add(id);
      const params =
        typeof b.params === "object" && b.params !== null && !Array.isArray(b.params)
          ? { ...(b.params as Record<string, unknown>) }
          : {};
      return { id, kind: typeof b.kind === "string" ? b.kind : "", params };
    });
}

function isSchedulePreset(cron: string): boolean {
  return SCHEDULE_PRESETS.some((p) => p.value !== "" && p.value === cron);
}

/** Split a stack into its fixed ends and the reorderable middle. */
function splitStack(blocks: Block[]): Stack {
  const head = blocks.find((b) => b.kind === "start") || null;
  const tail = blocks.find((b) => b.kind === "output") || null;
  const middle = blocks.filter((b) => b !== head && b !== tail);
  return { head, middle, tail };
}

function joinStack({ head, middle, tail }: Stack): Block[] {
  return [head, ...middle, tail].filter((b): b is Block => Boolean(b));
}

interface ParamFieldProps {
  param: NodeParamSpec;
  value: unknown;
  onChange: (v: unknown) => void;
  disabled?: boolean;
}

function ParamField({ param, value, onChange, disabled }: ParamFieldProps) {
  const label = param.label || param.name;
  if (param.type === "text") {
    return (
      <div className="nodes-field">
        <label className="nodes-field-label">{label}</label>
        <Input.TextArea
          value={value == null ? "" : String(value)}
          maxLength={param.max || 1000}
          autoSize={{ minRows: 2, maxRows: 6 }}
          placeholder="e.g. a fox walking through snow at dawn"
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
        />
      </div>
    );
  }
  if (param.type === "select") {
    return (
      <div className="nodes-field">
        <label className="nodes-field-label">{label}</label>
        <Select
          size="large"
          value={typeof value === "string" ? value : undefined}
          disabled={disabled}
          options={(param.options || []).map((o) => ({ value: o, label: o }))}
          onChange={onChange}
          style={{ width: "100%" }}
        />
      </div>
    );
  }
  return (
    <div className="nodes-field">
      <label className="nodes-field-label">{label}</label>
      <InputNumber
        size="large"
        value={typeof value === "number" && Number.isFinite(value) ? value : null}
        min={param.min}
        max={param.max}
        step={param.type === "int" ? 1 : 0.5}
        precision={param.type === "int" ? 0 : 1}
        disabled={disabled}
        onChange={(v) => onChange(v)}
        style={{ width: "100%" }}
      />
    </div>
  );
}

/** The visual block. `grip` is the drag handle, when the block can move. */
interface BlockCardProps {
  spec: NodeBlockSpec;
  block: Block;
  error?: string;
  running: boolean;
  grip?: React.ReactNode;
  canUp?: boolean;
  canDown?: boolean;
  onUp?: () => void;
  onDown?: () => void;
  onRemove?: () => void;
  onParam?: (name: string, value: unknown) => void;
  label?: string;
}

function BlockCard({ spec, block, error, running, grip, canUp, canDown, onUp, onDown, onRemove, onParam, label }: BlockCardProps) {
  return (
    <section className={`nodes-block ${error ? "has-error" : ""}`} style={{ "--block-color": spec.color } as React.CSSProperties} aria-label={spec.label}>
      <header className="nodes-block-head">
        {grip}
        <span className="nodes-block-title">{spec.label}</span>
        <span className="nodes-block-cat">{CATEGORY_LABEL[spec.category] || spec.category}</span>
      </header>
      {spec.params.length > 0 && (
        <div className="nodes-block-body">
          {spec.params.map((p) => (
            <ParamField
              key={p.name}
              param={p}
              value={block.params?.[p.name]}
              disabled={running}
              onChange={(v) => onParam?.(p.name, v)}
            />
          ))}
        </div>
      )}
      {error && <div className="nodes-block-error" role="alert">{error}</div>}
      {onRemove && (
        <footer className="nodes-block-actions">
          <Button size="large" icon={<ArrowUp size={16} />} aria-label={`Move ${label} up`}
            disabled={!canUp || running} onClick={onUp} />
          <Button size="large" icon={<ArrowDown size={16} />} aria-label={`Move ${label} down`}
            disabled={!canDown || running} onClick={onDown} />
          <Button size="large" danger icon={<Trash2 size={16} />} aria-label={`Remove ${label}`}
            disabled={running} onClick={onRemove} />
        </footer>
      )}
    </section>
  );
}

const HOLD_MS = 280;
const HOLD_SLOP_PX = 8;
const NOT_DRAGGABLE = "input, textarea, select, button, a, .ant-select, .ant-input-number, .ant-input, .ant-btn";

/** A middle block inside the magnetic stack: lifts, follows, and snaps.
 *  Pick it up by the grip, or hold the block body for a moment (touch or mouse).
 *  Moving before the hold completes scrolls the page as usual. */
interface StackItemProps {
  block: Block;
  spec: NodeBlockSpec;
  error?: string;
  running: boolean;
  index: number;
  count: number;
  onParam: (name: string, value: unknown) => void;
  onUp: () => void;
  onDown: () => void;
  onRemove: () => void;
}

type Press = { origin: { x: number; y: number }; timer: ReturnType<typeof setTimeout> };

function StackItem({ block, spec, error, running, index, count, onParam, onUp, onDown, onRemove }: StackItemProps) {
  const controls = useDragControls();
  const press = useRef<Press | null>(null);

  const cancelHold = () => {
    if (press.current) {
      clearTimeout(press.current.timer);
      press.current = null;
    }
  };
  // a hold still pending when the view unmounts must not start a drag later
  useEffect(() => cancelHold, []);
  const onPressStart = (e: React.PointerEvent<HTMLDivElement>) => {
    if (running || e.button > 0) return;
    if ((e.target as HTMLElement).closest(NOT_DRAGGABLE)) return;
    const native = e.nativeEvent;
    const origin = { x: e.clientX, y: e.clientY };
    cancelHold();
    press.current = {
      origin,
      timer: setTimeout(() => {
        press.current = null;
        controls.start(native);
        if (typeof navigator !== "undefined" && navigator.vibrate) navigator.vibrate(12);
      }, HOLD_MS),
    };
  };
  const onPressMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const p = press.current;
    if (p && Math.hypot(e.clientX - p.origin.x, e.clientY - p.origin.y) > HOLD_SLOP_PX) cancelHold();
  };

  return (
    <Reorder.Item
      value={block}
      dragListener={false}
      dragControls={controls}
      as="div"
      className="nodes-item"
      onPointerDown={onPressStart}
      onPointerMove={onPressMove}
      onPointerUp={cancelHold}
      onPointerCancel={cancelHold}
      onPointerLeave={cancelHold}
      initial={{ opacity: 0, scale: 0.96 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: 0.96 }}
      whileDrag={{ scale: 1.03, zIndex: 20, boxShadow: "0 12px 28px rgba(16, 24, 40, 0.16)" }}
      transition={{ type: "spring", stiffness: 520, damping: 42 }}
      onDragEnd={() => {
        // a short tick when the block snaps home, where the device supports it
        if (typeof navigator !== "undefined" && navigator.vibrate) navigator.vibrate(8);
      }}
    >
      <BlockCard
        spec={spec}
        block={block}
        error={error}
        running={running}
        label={spec.label}
        canUp={index > 0}
        canDown={index < count - 1}
        onUp={onUp}
        onDown={onDown}
        onRemove={onRemove}
        onParam={onParam}
        grip={
          <button
            type="button"
            className="nodes-grip"
            aria-label={`Drag ${spec.label} to reorder`}
            disabled={running}
            onPointerDown={(e) => controls.start(e.nativeEvent)}
          >
            <GripVertical size={18} />
          </button>
        }
      />
    </Reorder.Item>
  );
}

interface NodesViewProps {
  onOpenJobs?: () => void;
}

export default function NodesView({ onOpenJobs }: NodesViewProps) {
  const { message } = AntApp.useApp();
  const [kinds, setKinds] = useState<NodeKinds>({});
  const [graphs, setGraphs] = useState<NodeGraph[]>([]);
  const [graphId, setGraphId] = useState<string | null>(null);
  const [name, setName] = useState("My first flow");
  const [blocks, setBlocks] = useState<Block[]>([]);
  const [verdict, setVerdict] = useState<NodeCheck>({ ok: false, errors: [] });
  const [addOpen, setAddOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [scheduleCron, setScheduleCron] = useState("");
  const [scheduleCustom, setScheduleCustom] = useState(false);
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [nextRun, setNextRun] = useState<string | null>(null);
  const [kindsState, setKindsState] = useState<"loading" | "ready" | "error">("loading");
  const [run, setRun] = useState<NodeRun | null>(null);
  // Guards against late/out-of-order async replies landing on a view that
  // has moved on (unmounted, a newer check, a different graph picked).
  const mountedRef = useRef(true);
  const checkSeqRef = useRef(0);
  const graphSeqRef = useRef(0);
  const busyRef = useRef(false);
  const pollInFlightRef = useRef(false);
  const runToastRef = useRef<string | null>(null);
  const activeRunIdRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const refreshGraphs = () => {
    api.nodeGraphs()
      .then((d) => { if (mountedRef.current) setGraphs(d.graphs || []); })
      .catch(() => {});
  };

  const loadKinds = useCallback(() => {
    setKindsState("loading");
    api.nodeKinds()
      .then((d) => {
        if (!mountedRef.current) return;
        setKinds(d.kinds || {});
        setBlocks((prev) => (prev.length ? prev : starterStack(d.kinds || {})));
        setKindsState("ready");
      })
      .catch((e) => {
        if (!mountedRef.current) return;
        setKindsState("error");
        message.error(errText(e));
      });
  }, [message]);

  useEffect(() => {
    loadKinds();
    refreshGraphs();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadKinds]);

  // validate as the stack changes (debounced), so errors show on the block itself
  useEffect(() => {
    if (!blocks.length) return undefined;
    // The stack changed: the previous verdict (and its per-block errors) no
    // longer describes these blocks, so Run must not trust it while the
    // debounce + request are in flight.
    setVerdict({ ok: false, errors: [] });
    const seq = ++checkSeqRef.current;
    const t = setTimeout(() => {
      api.nodeCheck(blocks)
        .then((v) => {
          if (mountedRef.current && checkSeqRef.current === seq) setVerdict(v);
        })
        .catch(() => {
          if (mountedRef.current && checkSeqRef.current === seq) {
            setVerdict({ ok: false, errors: [{ message: "Couldn't validate this flow", block: null }] });
          }
        });
    }, 220);
    return () => clearTimeout(t);
  }, [blocks]);

  // poll the active run until it finishes; keyed on id+status (not the run
  // object) so each reply does not tear down and recreate the interval,
  // and overlapping replies can neither double-toast nor regress status
  const runId = run?.id || null;
  const runStatus = run?.status || null;
  useEffect(() => {
    if (!runId || runStatus !== "running") return undefined;
    activeRunIdRef.current = runId;
    const t = setInterval(() => {
      if (pollInFlightRef.current) return;
      pollInFlightRef.current = true;
      api.nodeRun(runId)
        .then((r) => {
          // a reply landing after the user switched flows must not
          // resurrect the previous graph's run on the new one
          if (!mountedRef.current || activeRunIdRef.current !== runId) return;
          setRun(r);
          if (r.status === "succeeded" && runToastRef.current !== `${r.id}:succeeded`) {
            runToastRef.current = `${r.id}:succeeded`;
            message.success("Flow finished");
          }
          if (r.status === "failed" && runToastRef.current !== `${r.id}:failed`) {
            runToastRef.current = `${r.id}:failed`;
            message.error((r.error && "message" in r.error && r.error.message) || "Flow failed");
          }
        })
        .catch((e) => {
          // A run that is gone (server restarted, history cleared, another tab
          // deleted it) answers 404 forever. Silently retrying left the flow
          // stuck on "running" with no explanation, so stop and say so.
          if (!mountedRef.current || activeRunIdRef.current !== runId) return;
          if (!(e instanceof ApiError) || e.status !== 404) return; // transient: keep polling
          activeRunIdRef.current = null;
          setRun((prev) =>
            prev && prev.id === runId
              ? {
                  ...prev,
                  status: "failed",
                  error: { message: "This run no longer exists on the server.", block: null },
                }
              : prev,
          );
          if (runToastRef.current !== `${runId}:gone`) {
            runToastRef.current = `${runId}:gone`;
            message.warning("That flow run no longer exists — run the flow again.");
          }
        })
        .finally(() => { pollInFlightRef.current = false; });
    }, 2000);
    return () => {
      clearInterval(t);
      if (activeRunIdRef.current === runId) activeRunIdRef.current = null;
    };
  }, [runId, runStatus, message]);

  const errorsByIndex = useMemo(() => {
    const map: Record<number, string> = {};
    for (const e of verdict.errors || []) {
      if (e.block !== null && e.block !== undefined) map[e.block] = e.message;
    }
    return map;
  }, [verdict]);

  const { head, middle, tail } = splitStack(blocks);
  const running = run?.status === "running";
  const indexOf = (id: string) => blocks.findIndex((b) => b.id === id);
  const errorFor = (id: string) => errorsByIndex[indexOf(id)];

  // functional updates: rapid edits/reorders apply to the latest stack,
  // never to the render-closure snapshot they were created from
  const patchParam = (id: string, name: string, value: unknown) =>
    setBlocks((prev) => prev.map((b) => (b.id === id ? { ...b, params: { ...b.params, [name]: value } } : b)));
  const moveBy = (id: string, delta: number) =>
    setBlocks((prev) => {
      const { head: h, middle: m, tail: t } = splitStack(prev);
      const i = m.findIndex((b) => b.id === id);
      const j = i + delta;
      if (i < 0 || j < 0 || j >= m.length) return prev;
      const next = [...m];
      [next[i], next[j]] = [next[j], next[i]];
      return joinStack({ head: h, middle: next, tail: t });
    });
  const removeBlock = (id: string) => setBlocks((prev) => prev.filter((b) => b.id !== id));
  const onReorder = (nextMiddle: Block[]) =>
    setBlocks((prev) => {
      const { head: h, tail: t } = splitStack(prev);
      return joinStack({ head: h, middle: nextMiddle, tail: t });
    });

  const addKind = (kind: string) => {
    const spec = kinds[kind];
    if (!spec) return;
    if (blocks.length >= MAX_BLOCKS) {
      message.warning(`A flow can have at most ${MAX_BLOCKS} blocks`);
      return;
    }
    const fresh = makeBlock(kind, spec);
    setBlocks((prev) => {
      if (prev.length >= MAX_BLOCKS) return prev;
      const { head: h, middle: m, tail: t } = splitStack(prev);
      return joinStack({ head: h, middle: [...m, fresh], tail: t });
    });
    setAddOpen(false);
  };

  const loadGraph = (id: string) => {
    if (!id) return;
    const seq = ++graphSeqRef.current;
    api.nodeGraph(id).then((g) => {
      if (!mountedRef.current || graphSeqRef.current !== seq) return;
      setGraphId(g.id);
      setName(g.name);
      setBlocks(normalizeLoadedBlocks(g.blocks));
      const cron = g.schedule_cron || "";
      setScheduleCron(cron);
      setScheduleCustom(Boolean(cron) && !isSchedulePreset(cron));
      setScheduleEnabled(Boolean(g.schedule_enabled));
      setNextRun(g.next_run_at || null);
      setRun(null);
    }).catch((e) => {
      if (mountedRef.current && graphSeqRef.current === seq) message.error(errText(e));
    });
  };
  const newFlow = () => {
    setGraphId(null);
    setName("New flow");
    setBlocks(starterStack(kinds));
    setScheduleCron("");
    setScheduleCustom(false);
    setScheduleEnabled(false);
    setNextRun(null);
    setRun(null);
  };

  const save = async () => {
    if (busyRef.current) return null;  // single-flight even within one tick
    const trimmed = name.trim();
    if (!trimmed) {
      message.warning("Give this flow a name first");
      return null;
    }
    busyRef.current = true;
    setBusy(true);
    const graphSeqAtSave = graphSeqRef.current;
    try {
      const res = await api.nodeSave({
        id: graphId, name: trimmed, blocks,
        schedule_cron: scheduleCron, schedule_enabled: scheduleEnabled && Boolean(scheduleCron),
      });
      if (mountedRef.current) {
        // the user may have opened another flow while saving: only sync
        // id/next-run if still looking at the graph that was saved
        if (graphSeqRef.current === graphSeqAtSave) {
          setGraphId(res.graph.id);
          setNextRun(res.graph.next_run_at || null);
        }
        refreshGraphs();
        message.success("Flow saved");
      }
      return res.graph.id;
    } catch (e) {
      if (mountedRef.current) message.error(errText(e));
      return null;
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  };

  const startRun = async () => {
    if (busy || running) return;
    const id = await save();
    if (!id) return;
    try {
      const started = await api.nodeStartRun(id);
      setRun({ id: started.id, graph_id: id, status: started.status, steps: [], output: {}, error: null });
    } catch (e) {
      message.error(errText(e));
    }
  };

  const deleteGraph = async () => {
    if (!graphId || deleting) return;
    setDeleting(true);
    try {
      await api.nodeDelete(graphId);
      if (!mountedRef.current) return;
      newFlow();
      refreshGraphs();
      message.success("Flow deleted");
    } catch (e) {
      message.error(errText(e));
    } finally {
      if (mountedRef.current) setDeleting(false);
    }
  };

  const stepLabel = (step: { kind: string }) => kinds[step.kind]?.label || step.kind;
  const lastJob = [...(run?.steps || [])].reverse().find((s) => s.job_id)?.job_id;
  const schedulePreset = scheduleCustom || (scheduleCron && !isSchedulePreset(scheduleCron))
    ? "__custom__"
    : scheduleCron;

  return (
    <div className="wv-section-wrap nodes-wrap">
      <div className="nodes-toolbar">
        <Select
          size="large"
          className="nodes-picker"
          placeholder="Open a saved flow"
          disabled={running}
          value={graphId || undefined}
          onChange={loadGraph}
          options={graphs.map((g) => ({ value: g.id, label: g.name }))}
          notFoundContent={<span className="nodes-muted">No saved flows yet</span>}
        />
        <Button size="large" disabled={running} onClick={newFlow}>New</Button>
      </div>

      <Input
        size="large"
        className="nodes-name"
        value={name}
        maxLength={80}
        onChange={(e) => setName(e.target.value)}
        disabled={running}
        aria-label="Flow name"
      />

      <div className="nodes-stack" aria-label="Flow blocks">
        {head && kinds[head.kind] && (
          <div className="nodes-item nodes-item-fixed">
            <BlockCard spec={kinds[head.kind]} block={head} error={errorFor(head.id)} running={running}
              label={kinds[head.kind].label} onParam={() => {}} />
          </div>
        )}

        <Reorder.Group axis="y" values={middle} onReorder={onReorder} as="div" className="nodes-middle">
          {middle.map((block, index) => {
            const spec = kinds[block.kind];
            if (!spec) return null;
            return (
              <StackItem
                key={block.id}
                block={block}
                spec={spec}
                error={errorFor(block.id)}
                running={running}
                index={index}
                count={middle.length}
                onParam={(name, value) => patchParam(block.id, name, value)}
                onUp={() => moveBy(block.id, -1)}
                onDown={() => moveBy(block.id, 1)}
                onRemove={() => removeBlock(block.id)}
              />
            );
          })}
        </Reorder.Group>

        {tail && kinds[tail.kind] && (
          <div className="nodes-item nodes-item-fixed nodes-item-tail">
            <BlockCard spec={kinds[tail.kind]} block={tail} error={errorFor(tail.id)} running={running}
              label={kinds[tail.kind].label} onParam={() => {}} />
          </div>
        )}
      </div>

      <Button
        size="large"
        block
        className="nodes-add"
        icon={<Plus size={18} />}
        disabled={running}
        onClick={() => setAddOpen(true)}
      >
        Add block
      </Button>

      {run && (
        <motion.div
          className={`nodes-run nodes-run-${run.status}`}
          role="status"
          aria-live="polite"
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
        >
          <Typography.Text strong>
            {run.status === "running" && "Running…"}
            {run.status === "succeeded" && "Finished"}
            {run.status === "failed" && "Stopped"}
          </Typography.Text>
          <ol className="nodes-run-steps">
            {(run.steps || []).map((s, i) => (
              <li key={i}>
                {stepLabel(s)} — {s.status === "queued" ? "waiting in queue" : s.status}
                {s.job_id && <span className="nodes-muted"> · job {String(s.job_id).slice(0, 8)}</span>}
              </li>
            ))}
          </ol>
          {run.status === "succeeded" && (
            <>
              <Typography.Text type="secondary">
                Output: {run.output?.kind === "image" ? "a still image" : "a video"}.
              </Typography.Text>
              {run.output?.kind === "image" ? (
                <img className="nodes-preview" src={api.nodeOutputUrl(run.id)} alt="Flow output" />
              ) : (
                <video className="nodes-preview" src={api.nodeOutputUrl(run.id)} controls playsInline preload="metadata" />
              )}
            </>
          )}
          {run.status === "failed" && run.error && "message" in run.error && run.error.message && (
            <Typography.Text type="danger">{run.error.message}</Typography.Text>
          )}
          {run.status === "failed" && (
            <Button size="middle" className="nodes-retry" onClick={startRun} loading={running || busy} disabled={busy}>
              Try again
            </Button>
          )}
          {run.status !== "running" && lastJob && onOpenJobs && (
            <Button size="middle" className="nodes-open-jobs" onClick={onOpenJobs}>Open in Jobs</Button>
          )}
        </motion.div>
      )}

      <div className="nodes-dock" role="toolbar" aria-label="Flow actions">
        <div className="nodes-dock-status">
          {verdict.ok ? (
            <span className="nodes-ok">Ready to run</span>
          ) : (
            <span className="nodes-bad">{verdict.errors?.[0]?.message || "Checking…"}</span>
          )}
        </div>
        <Space.Compact className="nodes-dock-buttons">
          <Button size="large" icon={<Save size={16} />} loading={busy} disabled={running || busy} onClick={save}>Save</Button>
          <Button size="large" type="primary" icon={<Play size={16} />} disabled={!verdict.ok || running || busy}
            loading={running} onClick={startRun}>
            Run
          </Button>
        </Space.Compact>
        <div className="nodes-dock-foot">
          <Select
            size="small"
            className="nodes-picker-small"
            placeholder="Saved flows"
            disabled={running}
            value={graphId || undefined}
            onChange={loadGraph}
            options={graphs.map((g) => ({ value: g.id, label: g.name }))}
            notFoundContent={<span className="nodes-muted">No saved flows yet</span>}
          />
          <Select
            size="small"
            className="nodes-schedule"
            aria-label="Flow schedule"
            value={schedulePreset}
            disabled={running}
            options={SCHEDULE_PRESETS}
            onChange={(v: string) => {
              if (v === "__custom__") {
                setScheduleCustom(true);  // was: swallowed, so the input never showed
              } else {
                setScheduleCustom(false);
                setScheduleCron(v);
                if (!v) setScheduleEnabled(false);
              }
            }}
          />
          {schedulePreset === "__custom__" && (
            <Input
              size="small"
              className="nodes-schedule-cron"
              style={{ width: 170 }}
              value={scheduleCron}
              disabled={running}
              onChange={(e) => {
                const v = e.target.value;
                setScheduleCron(v);
                if (!v.trim()) setScheduleEnabled(false);
              }}
              placeholder="minute hour dom month dow"
              aria-label="Cron expression"
            />
          )}
          <Switch
            size="small"
            checked={scheduleEnabled}
            disabled={running || !scheduleCron}
            onChange={setScheduleEnabled}
            aria-label="Enable schedule"
          />
          {scheduleEnabled && nextRun && (
            <span className="nodes-muted">Next: {new Date(nextRun).toLocaleString()}</span>
          )}
          {graphId && (
            <Popconfirm
              title="Delete this flow?"
              description="The saved flow will be permanently deleted."
              okText="Delete"
              okButtonProps={{ danger: true }}
              cancelText="Keep"
              onConfirm={() => void deleteGraph()}
            >
              <Button type="text" danger size="small" disabled={running || deleting} loading={deleting}>
                Delete flow
              </Button>
            </Popconfirm>
          )}
        </div>
      </div>

      <Drawer
        title="Add a block"
        placement="bottom"
        height="auto"
        open={addOpen}
        onClose={() => setAddOpen(false)}
        className="nodes-drawer"
      >
        {kindsState === "loading" ? (
          <EmptyState description="Loading blocks…" />
        ) : kindsState === "error" ? (
          <EmptyState description="Couldn't load blocks">
            <Button onClick={loadKinds}>Retry</Button>
          </EmptyState>
        ) : Object.keys(kinds).length === 0 ? (
          <EmptyState description="No blocks available" />
        ) : (
          <div className="nodes-kind-grid">
            {Object.entries(kinds)
              .filter(([key]) => key !== "start" && !(key === "output" && tail))
              .map(([key, spec]) => (
                <button
                  key={key}
                  type="button"
                  className="nodes-kind"
                  style={{ "--block-color": spec.color } as React.CSSProperties}
                  onClick={() => addKind(key)}
                >
                  <span className="nodes-kind-name">{spec.label}</span>
                  <span className="nodes-kind-cat">{CATEGORY_LABEL[spec.category] || spec.category}</span>
                </button>
              ))}
          </div>
        )}
      </Drawer>
    </div>
  );
}
