import React, { useEffect, useMemo, useRef, useState } from "react";
import { App as AntApp, Button, Drawer, Empty, Input, InputNumber, Select, Space, Typography } from "antd";
import { motion, Reorder, useDragControls } from "framer-motion";
import { ArrowDown, ArrowUp, GripVertical, Play, Plus, Save, Trash2 } from "lucide-react";
import { api } from "../api";

/**
 * Antwan Nodes — a Scratch-style block editor for video pipelines.
 *
 * The flow is a vertical stack: "When started" first, "Finish" last, and the
 * blocks in between can be dragged by their grip. A dragged block lifts, the
 * others flow aside, and it snaps into the slot under your finger. Every
 * change is validated live; Run needs a valid stack (backend/app/nodes.py).
 */

const CATEGORY_LABEL = { events: "Events", input: "Input", make: "Make", edit: "Edit" };
const MAX_BLOCKS = 20;

let uidCounter = 0;
function newId() {
  uidCounter += 1;
  return `b${Date.now().toString(36)}${uidCounter.toString(36)}${Math.random().toString(36).slice(2, 5)}`;
}

function defaultParams(spec) {
  const out = {};
  for (const p of spec.params) {
    if (p.default !== undefined) out[p.name] = p.default;
    else out[p.name] = p.type === "text" ? "" : undefined;
  }
  return out;
}

function makeBlock(kind, spec, params) {
  return { id: newId(), kind, params: params || defaultParams(spec) };
}

function starterStack(kinds) {
  const get = (k) => kinds[k] || { params: [] };
  return [
    makeBlock("start", get("start"), {}),
    makeBlock("prompt", get("prompt"), { text: "" }),
    makeBlock("generate", get("generate"), { length: 49, resolution: "832x480" }),
    makeBlock("output", get("output"), {}),
  ];
}

/** Split a stack into its fixed ends and the reorderable middle. */
function splitStack(blocks) {
  const head = blocks.find((b) => b.kind === "start") || null;
  const tail = blocks.find((b) => b.kind === "output") || null;
  const middle = blocks.filter((b) => b !== head && b !== tail);
  return { head, middle, tail };
}

function joinStack({ head, middle, tail }) {
  return [head, ...middle, tail].filter(Boolean);
}

function ParamField({ param, value, onChange, disabled }) {
  const label = param.label || param.name;
  if (param.type === "text") {
    return (
      <div className="nodes-field">
        <label className="nodes-field-label">{label}</label>
        <Input.TextArea
          value={value ?? ""}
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
          value={value}
          disabled={disabled}
          options={param.options.map((o) => ({ value: o, label: o }))}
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
        value={value}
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
function BlockCard({ spec, block, error, running, grip, canUp, canDown, onUp, onDown, onRemove, onParam, label }) {
  return (
    <section className={`nodes-block ${error ? "has-error" : ""}`} style={{ "--block-color": spec.color }} aria-label={spec.label}>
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
              onChange={(v) => onParam(p.name, v)}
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
function StackItem({ block, spec, error, running, index, count, onParam, onUp, onDown, onRemove }) {
  const controls = useDragControls();
  const press = useRef(null);

  const cancelHold = () => {
    if (press.current) {
      clearTimeout(press.current.timer);
      press.current = null;
    }
  };
  const onPressStart = (e) => {
    if (running || e.button > 0) return;
    if (e.target.closest(NOT_DRAGGABLE)) return;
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
  const onPressMove = (e) => {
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
            onPointerDown={(e) => controls.start(e)}
          >
            <GripVertical size={18} />
          </button>
        }
      />
    </Reorder.Item>
  );
}

export default function NodesView({ onOpenJobs }) {
  const { message } = AntApp.useApp();
  const [kinds, setKinds] = useState({});
  const [graphs, setGraphs] = useState([]);
  const [graphId, setGraphId] = useState(null);
  const [name, setName] = useState("My first flow");
  const [blocks, setBlocks] = useState([]);
  const [verdict, setVerdict] = useState({ ok: false, errors: [] });
  const [addOpen, setAddOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState(null);
  const checkTimer = useRef(null);

  const refreshGraphs = () => {
    api.nodeGraphs().then((d) => setGraphs(d.graphs || [])).catch(() => {});
  };

  useEffect(() => {
    api.nodeKinds()
      .then((d) => {
        setKinds(d.kinds || {});
        setBlocks((prev) => (prev.length ? prev : starterStack(d.kinds || {})));
      })
      .catch((e) => message.error(e.message));
    refreshGraphs();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [message]);

  // validate as the stack changes (debounced), so errors show on the block itself
  useEffect(() => {
    if (!blocks.length) return undefined;
    clearTimeout(checkTimer.current);
    checkTimer.current = setTimeout(() => {
      api.nodeCheck(blocks).then(setVerdict).catch(() => {});
    }, 220);
    return () => clearTimeout(checkTimer.current);
  }, [blocks]);

  // poll the active run until it finishes
  useEffect(() => {
    if (!run || run.status !== "running") return undefined;
    const t = setInterval(() => {
      api.nodeRun(run.id).then((r) => {
        setRun(r);
        if (r.status === "succeeded") message.success("Flow finished");
        if (r.status === "failed") message.error(r.error?.message || "Flow failed");
      }).catch(() => {});
    }, 2000);
    return () => clearInterval(t);
  }, [run, message]);

  const errorsByIndex = useMemo(() => {
    const map = {};
    for (const e of verdict.errors || []) {
      if (e.block !== null && e.block !== undefined) map[e.block] = e.message;
    }
    return map;
  }, [verdict]);

  const { head, middle, tail } = splitStack(blocks);
  const running = run?.status === "running";
  const indexOf = (id) => blocks.findIndex((b) => b.id === id);
  const errorFor = (id) => errorsByIndex[indexOf(id)];

  const setStack = (next) => setBlocks(next);
  const patchParam = (id, name, value) =>
    setStack(blocks.map((b) => (b.id === id ? { ...b, params: { ...b.params, [name]: value } } : b)));
  const moveBy = (id, delta) => {
    const i = middle.findIndex((b) => b.id === id);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= middle.length) return;
    const next = [...middle];
    [next[i], next[j]] = [next[j], next[i]];
    setStack(joinStack({ head, middle: next, tail }));
  };
  const removeBlock = (id) => setStack(blocks.filter((b) => b.id !== id));
  const onReorder = (nextMiddle) => setStack(joinStack({ head, middle: nextMiddle, tail }));

  const addKind = (kind) => {
    const spec = kinds[kind];
    if (!spec) return;
    if (blocks.length >= MAX_BLOCKS) {
      message.warning(`A flow can have at most ${MAX_BLOCKS} blocks`);
      return;
    }
    setStack(joinStack({ head, middle: [...middle, makeBlock(kind, spec)], tail }));
    setAddOpen(false);
  };

  const loadGraph = (id) => {
    if (!id) return;
    api.nodeGraph(id).then((g) => {
      setGraphId(g.id);
      setName(g.name);
      setBlocks(g.blocks.map((b) => ({ ...b, id: b.id || newId() })));
      setRun(null);
    }).catch((e) => message.error(e.message));
  };
  const newFlow = () => {
    setGraphId(null);
    setName("New flow");
    setBlocks(starterStack(kinds));
    setRun(null);
  };

  const save = async () => {
    setBusy(true);
    try {
      const res = await api.nodeSave({ id: graphId, name, blocks });
      setGraphId(res.graph.id);
      refreshGraphs();
      message.success("Flow saved");
      return res.graph.id;
    } catch (e) {
      message.error(e.message);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const startRun = async () => {
    const id = await save();
    if (!id) return;
    try {
      const started = await api.nodeStartRun(id);
      setRun({ id: started.id, status: started.status, steps: [], output: {}, error: {} });
    } catch (e) {
      message.error(e.message);
    }
  };

  const deleteGraph = async () => {
    if (!graphId) return;
    try {
      await api.nodeDelete(graphId);
      newFlow();
      refreshGraphs();
    } catch (e) {
      message.error(e.message);
    }
  };

  const stepLabel = (step) => kinds[step.kind]?.label || step.kind;
  const lastJob = [...(run?.steps || [])].reverse().find((s) => s.job_id)?.job_id;

  return (
    <div className="wv-section-wrap nodes-wrap">
      <div className="nodes-toolbar">
        <Select
          size="large"
          className="nodes-picker"
          placeholder="Open a saved flow"
          value={graphId || undefined}
          onChange={loadGraph}
          options={graphs.map((g) => ({ value: g.id, label: g.name }))}
          notFoundContent={<span className="nodes-muted">No saved flows yet</span>}
        />
        <Button size="large" onClick={newFlow}>New</Button>
      </div>

      <Input
        size="large"
        className="nodes-name"
        value={name}
        maxLength={80}
        onChange={(e) => setName(e.target.value)}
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
                {stepLabel(s)} — {s.status === "queued" ? "queued on the GPU" : s.status}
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
          {run.status === "failed" && run.error?.message && (
            <Typography.Text type="danger">{run.error.message}</Typography.Text>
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
          <Button size="large" icon={<Save size={16} />} loading={busy} disabled={running} onClick={save}>Save</Button>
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
            value={graphId || undefined}
            onChange={loadGraph}
            options={graphs.map((g) => ({ value: g.id, label: g.name }))}
            notFoundContent={<span className="nodes-muted">No saved flows yet</span>}
          />
          {graphId && (
            <Button type="text" danger size="small" disabled={running} onClick={deleteGraph}>
              Delete flow
            </Button>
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
        {Object.keys(kinds).length === 0 ? (
          <Empty description="Blocks are loading" />
        ) : (
          <div className="nodes-kind-grid">
            {Object.entries(kinds)
              .filter(([key]) => key !== "start" && !(key === "output" && tail))
              .map(([key, spec]) => (
                <button
                  key={key}
                  type="button"
                  className="nodes-kind"
                  style={{ "--block-color": spec.color }}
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
