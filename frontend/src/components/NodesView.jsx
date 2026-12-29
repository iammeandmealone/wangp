import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { App as AntApp, Button, Drawer, Empty, Input, InputNumber, Select, Space, Typography } from "antd";
import { ArrowDown, ArrowUp, Play, Plus, Save, Trash2 } from "lucide-react";
import { api } from "../api";

/**
 * Antwan Nodes — a Scratch-style block editor for video pipelines.
 * The graph is a vertical stack: the hat block first, Finish last, and each
 * block between them changes the media (see backend/app/nodes.py). Tap a
 * block to edit it, use ↑ ↓ to reorder, and Run when the stack is valid.
 */

const CATEGORY_LABEL = { events: "Events", input: "Input", make: "Make", edit: "Edit" };

const EMPTY_STACK = [
  { kind: "start", params: {} },
  { kind: "prompt", params: { text: "" } },
  { kind: "generate", params: { length: 49, resolution: "832x480" } },
  { kind: "output", params: {} },
];

function defaultParams(spec) {
  const out = {};
  for (const p of spec.params) {
    if (p.default !== undefined) out[p.name] = p.default;
    else out[p.name] = p.type === "text" ? "" : undefined;
  }
  return out;
}

function ParamField({ spec, param, value, onChange, disabled }) {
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

export default function NodesView() {
  const { message } = AntApp.useApp();
  const [kinds, setKinds] = useState({});
  const [graphs, setGraphs] = useState([]);
  const [graphId, setGraphId] = useState(null);
  const [name, setName] = useState("My first flow");
  const [blocks, setBlocks] = useState(EMPTY_STACK);
  const [verdict, setVerdict] = useState({ ok: false, errors: [] });
  const [addOpen, setAddOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState(null);
  const checkTimer = useRef(null);

  const refreshGraphs = useCallback(() => {
    api.nodeGraphs().then((d) => setGraphs(d.graphs || [])).catch(() => {});
  }, []);

  useEffect(() => {
    api.nodeKinds().then((d) => setKinds(d.kinds || {})).catch((e) => message.error(e.message));
    refreshGraphs();
  }, [message, refreshGraphs]);

  // validate as the stack changes (debounced), so errors show on the block itself
  useEffect(() => {
    clearTimeout(checkTimer.current);
    checkTimer.current = setTimeout(() => {
      api.nodeCheck(blocks).then(setVerdict).catch(() => {});
    }, 250);
    return () => clearTimeout(checkTimer.current);
  }, [blocks]);

  // poll the active run until it finishes
  useEffect(() => {
    if (!run || run.status !== "running") return undefined;
    const t = setInterval(() => {
      api.nodeRun(run.id).then((r) => {
        setRun(r);
        if (r.status !== "running") {
          if (r.status === "succeeded") message.success("Flow finished");
          else message.error(r.error?.message || "Flow failed");
        }
      }).catch(() => {});
    }, 2000);
    return () => clearInterval(t);
  }, [run, message]);

  const errorsByBlock = useMemo(() => {
    const map = {};
    for (const e of verdict.errors || []) {
      if (e.block !== null && e.block !== undefined) map[e.block] = e.message;
    }
    return map;
  }, [verdict]);

  const updateBlock = (index, patch) => {
    setBlocks((prev) => prev.map((b, i) => (i === index ? { ...b, ...patch, params: { ...b.params, ...(patch.params || {}) } } : b)));
  };
  const move = (index, delta) => {
    setBlocks((prev) => {
      const j = index + delta;
      if (j < 1 || j >= prev.length - 1 || index < 1 || index >= prev.length - 1) return prev;
      const next = [...prev];
      [next[index], next[j]] = [next[j], next[index]];
      return next;
    });
  };
  const remove = (index) => setBlocks((prev) => prev.filter((_, i) => i !== index));
  const addKind = (kind) => {
    const spec = kinds[kind];
    if (!spec) return;
    setBlocks((prev) => {
      if (prev.length >= 20) {
        message.warning("A flow can have at most 20 blocks");
        return prev;
      }
      const at = prev.findIndex((b) => b.kind === "output");
      const block = { kind, params: defaultParams(spec) };
      if (at === -1) return [...prev, block];
      return [...prev.slice(0, at), block, ...prev.slice(at)];
    });
    setAddOpen(false);
  };

  const loadGraph = (id) => {
    if (!id) return;
    api.nodeGraph(id).then((g) => {
      setGraphId(g.id);
      setName(g.name);
      setBlocks(g.blocks);
      setRun(null);
    }).catch((e) => message.error(e.message));
  };
  const newFlow = () => {
    setGraphId(null);
    setName("New flow");
    setBlocks(EMPTY_STACK);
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

  const running = run?.status === "running";
  const stepLabel = (step) => {
    const spec = kinds[blocks[step.block]?.kind] || kinds[step.kind];
    return spec ? spec.label : step.kind;
  };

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
        {blocks.map((block, index) => {
          const spec = kinds[block.kind];
          if (!spec) return null;
          const fixed = block.kind === "start" || block.kind === "output";
          const error = errorsByBlock[index];
          return (
            <React.Fragment key={`${index}-${block.kind}`}>
              {index > 0 && <div className="nodes-notch" aria-hidden="true" />}
              <section
                className={`nodes-block ${error ? "has-error" : ""}`}
                style={{ "--block-color": spec.color }}
                aria-label={spec.label}
              >
                <header className="nodes-block-head">
                  <span className="nodes-block-title">{spec.label}</span>
                  <span className="nodes-block-cat">{CATEGORY_LABEL[spec.category] || spec.category}</span>
                </header>
                {spec.params.length > 0 && (
                  <div className="nodes-block-body">
                    {spec.params.map((p) => (
                      <ParamField
                        key={p.name}
                        spec={spec}
                        param={p}
                        value={block.params?.[p.name]}
                        disabled={running}
                        onChange={(v) => updateBlock(index, { params: { [p.name]: v } })}
                      />
                    ))}
                  </div>
                )}
                {error && <div className="nodes-block-error" role="alert">{error}</div>}
                {!fixed && (
                  <footer className="nodes-block-actions">
                    <Button size="large" icon={<ArrowUp size={16} />} aria-label={`Move ${spec.label} up`}
                      disabled={index <= 1 || running} onClick={() => move(index, -1)} />
                    <Button size="large" icon={<ArrowDown size={16} />} aria-label={`Move ${spec.label} down`}
                      disabled={index >= blocks.length - 2 || running} onClick={() => move(index, 1)} />
                    <Button size="large" danger icon={<Trash2 size={16} />} aria-label={`Remove ${spec.label}`}
                      disabled={running} onClick={() => remove(index)} />
                  </footer>
                )}
              </section>
            </React.Fragment>
          );
        })}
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
        <div className={`nodes-run nodes-run-${run.status}`} role="status" aria-live="polite">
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
            <Typography.Text type="secondary">
              Output: {run.output?.kind === "image" ? "a still image" : "a video"} — see Jobs for the files.
            </Typography.Text>
          )}
          {run.status === "failed" && run.error?.message && (
            <Typography.Text type="danger">{run.error.message}</Typography.Text>
          )}
        </div>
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
        {graphId && (
          <Button type="text" danger size="small" className="nodes-delete" disabled={running} onClick={deleteGraph}>
            Delete this flow
          </Button>
        )}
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
              .filter(([key]) => key !== "start" && !(key === "output" && blocks.some((b) => b.kind === "output")))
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
