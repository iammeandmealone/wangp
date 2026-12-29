import React, { useEffect, useState } from "react";
import { App as AntApp, Badge, Modal, Typography } from "antd";
import { AnimatePresence, motion } from "framer-motion";
import { Bot, CircleHelp, LayoutGrid, ListVideo, Plus, Settings, Workflow } from "lucide-react";
import { useAntwanCore } from "./store/useAntwanCore";
import type { Job } from "./types";
import CreateView from "./components/CreateView";
import JobsView from "./components/JobsView";
import GalleryView from "./components/GalleryView";
import OrisView from "./components/OrisView";
import SetupView from "./components/SetupView";
import NodesView from "./components/NodesView";

/** A job (or a prompt from Oris) loaded into Create; _nonce re-fires the prefill. */
type ReuseJob = Partial<Job> & { _nonce?: number };

const PAGE_KEYS: Record<string, string> = { "1": "oris", "2": "create", "3": "jobs", "4": "gallery", "5": "nodes", "6": "setup" };

const NAV_ITEMS = [
  { key: "oris", label: "Oris", icon: <Bot size={16} />, title: "Oris — Studio Agent" },
  { key: "create", label: "Create", icon: <Plus size={16} />, title: "Create video" },
  { key: "jobs", label: "Jobs", icon: <ListVideo size={16} />, title: "Jobs queue" },
  { key: "gallery", label: "Gallery", icon: <LayoutGrid size={16} />, title: "Gallery" },
  { key: "nodes", label: "Flow", icon: <Workflow size={16} />, title: "Flow" },
  { key: "setup", label: "Setup", icon: <Settings size={16} />, title: "Setup & GPU" },
];

export default function App() {
  const { message } = AntApp.useApp();
  const [page, setPage] = useState("oris");
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [reuseJob, setReuseJob] = useState<ReuseJob | null>(null);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const core = useAntwanCore(message);

  useEffect(() => {
    const map = PAGE_KEYS;
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target?.isContentEditable) return;
      if (e.key === "?") {
        e.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
      if (map[e.key]) {
        e.preventDefault();
        setPage(map[e.key]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleCreateSubmit = async (formData: FormData) => {
    const ok = await core.submitJob(formData);
    if (ok) setPage("jobs");
  };

  const activeNav = NAV_ITEMS.find((n) => n.key === page) || NAV_ITEMS[0];

  return (
    <div className="studio-shell">
      <aside className="studio-sidebar" aria-label="Studio navigation">
        <div className="studio-brand">
          <span className="brand-mark studio-brand-mark">A</span>
          <div>
            <div className="studio-brand-name">Antwan</div>
            <div className="studio-brand-sub">AI video studio</div>
          </div>
        </div>

        <nav className="studio-nav">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`studio-nav-item ${page === item.key ? "active" : ""}`}
              onClick={() => setPage(item.key)}
            >
              {page === item.key && (
                <motion.span
                  layoutId="nav-pill"
                  className="studio-nav-pill"
                  transition={{ type: "spring", stiffness: 460, damping: 36 }}
                />
              )}
              <span className="studio-nav-icon">{item.icon}</span>
              <span className="studio-nav-label">{item.label}</span>
              {item.key === "jobs" && core.runningCount > 0 && (
                <Badge count={core.runningCount} size="small" style={{ marginLeft: "auto" }} />
              )}
            </button>
          ))}
        </nav>

        <div className="studio-sidebar-footer">
          {core.jobs.length > 0 && (
            <div className="studio-recent">
              <div className="studio-recent-title">Recent</div>
              {core.jobs.slice(0, 3).map((j) => (
                <button
                  key={j.id}
                  type="button"
                  className="studio-recent-item"
                  onClick={() => setPage("jobs")}
                >
                  <span className={`studio-dot ${j.status === "completed" ? "ok" : j.status === "failed" ? "err" : "warn"}`} />
                  <span className="studio-recent-text">{(j.prompt || j.mode || "Video").slice(0, 26)}</span>
                </button>
              ))}
            </div>
          )}
          <button
            type="button"
            className="studio-status-btn"
            onClick={() => setPage("setup")}
          >
            <span className={`studio-dot ${core.gpuConnected ? "ok" : "warn"}`} />
            <span>
              {core.health?.mode === "colab"
                ? (core.gpuConnected ? "Colab GPU · AI" : "GPU not connected")
                : "WanGP · AI"}
            </span>
          </button>
          <div className="studio-console-line">
            ~/antwan@{core.instanceId}$ {core.runningCount}r · {core.queuedCount}q
            {core.liveJobs ? " · live" : ""}
          </div>
        </div>
        <button
          type="button"
          className="studio-nav-item studio-help-item"
          onClick={() => setShortcutsOpen(true)}
        >
          <span className="studio-nav-icon"><CircleHelp size={16} /></span>
          <span className="studio-nav-label">Shortcuts</span>
          <span className="studio-nav-kbd">?</span>
        </button>
      </aside>

      <div className="studio-main">
        <header className="studio-topbar">
          <h1 className="studio-topbar-title">{activeNav.title}</h1>
          <div className="studio-topbar-meta">
            <span className="studio-meta-pill">
              {String(core.health?.mode || "colab")} · {core.health?.wangp_found ? "wangp ready" : "checking"}
            </span>
            {page !== "create" && (
              <button
                type="button"
                className="studio-copilot-toggle"
                onClick={() => setPage("create")}
              >
                <Plus size={14} />
                <span>New video</span>
              </button>
            )}
            {page !== "oris" && (
              <button
                type="button"
                className={`studio-copilot-toggle ${copilotOpen ? "active" : ""}`}
                aria-expanded={copilotOpen}
                onClick={() => setCopilotOpen((v) => !v)}
              >
                <Bot size={14} />
                <span>Oris</span>
              </button>
            )}
          </div>
        </header>

        <main className="studio-content">
          <motion.div
            key={page}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.16, ease: "easeOut" }}
          >
          {page === "oris" && (
            <OrisView
              sessions={core.sessions}
              sessionId={core.sessionId}
              onSelectSession={core.setSessionId}
              onNewSession={core.newSession}
              onDeleteSession={core.deleteSession}
              messages={core.messages}
              sending={core.agentSending}
              error={core.agentError}
              onSend={core.sendToOris}
              onStop={core.stopOris}
              onUsePrompt={(text) => { setReuseJob({ prompt: text, _nonce: Date.now() }); setPage("create"); }}
              jobs={core.jobs}
            />
          )}
          {page === "create" && (
            <CreateView
              health={core.health}
              credStatus={core.credStatus}
              models={core.models}
              presets={core.presets}
              templates={core.templates}
              onGoSetup={() => setPage("setup")}
              onSubmit={handleCreateSubmit}
              onValidate={core.validateJob}
              submitting={core.submitting}
              validating={core.validating}
              formError={core.formError}
              wangpResult={core.wangpResult}
              reuseJob={reuseJob}
              onAskOris={(text) => { setCopilotOpen(true); core.sendToOris(text, "general"); }}
            />
          )}
          {page === "jobs" && (
            <JobsView
              jobs={core.jobs}
              onRefresh={core.loadJobs}
              onCancel={core.cancelJob}
              onRetry={core.retryJob}
              onDelete={core.deleteJob}
              onReuse={(job) => { setReuseJob({ ...job, _nonce: Date.now() }); setPage("create"); }}
              onGoCreate={() => setPage("create")}
            />
          )}
          {page === "gallery" && (
            <GalleryView jobs={core.jobs} onGoCreate={() => setPage("create")} />
          )}
          {page === "nodes" && <NodesView onOpenJobs={() => setPage("jobs")} />}
          {page === "setup" && (
            <SetupView
              credStatus={core.credStatus}
              instanceId={core.instanceId}
              onSwitchInstance={core.switchInstance}
              apiKey={core.apiKey}
              authRequired={core.authRequired}
              onSaveApiKey={core.updateApiKey}
              onSave={core.saveCredentials}
              onTestBridge={core.testBridge}
              onSendTestJob={async () => {
                const fd = new FormData();
                fd.append("mode", "text_to_video");
                fd.append("prompt", "A calm ocean wave at sunrise, slow cinematic shot");
                fd.append("resolution", "640x360");
                fd.append("video_length", "24");
                fd.append("num_inference_steps", "8");
                fd.append("seed", "42");
                if (await core.submitJob(fd)) setPage("jobs");
              }}
              saving={core.credSaving}
              testing={core.bridgeTesting}
              testResult={core.bridgeResult}
            />
          )}
          </motion.div>
        </main>
      </div>

      <AnimatePresence>
      {page !== "oris" && copilotOpen && (
        <motion.aside
          key="oris-copilot"
          initial={{ opacity: 0, x: 24 }}
          animate={{ opacity: 1, x: 0 }}
          exit={{ opacity: 0, x: 24 }}
          transition={{ duration: 0.16, ease: "easeOut" }}
          className="studio-copilot"
          aria-label="Oris copilot"
        >
          <div className="studio-copilot-head">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}><Bot size={15} /> Oris</span>
            <button type="button" className="studio-copilot-close" aria-label="Close Oris" onClick={() => setCopilotOpen(false)}>×</button>
          </div>
          <div className="studio-copilot-body">
            <OrisView
              sessions={core.sessions}
              sessionId={core.sessionId}
              onSelectSession={core.setSessionId}
              onNewSession={core.newSession}
              onDeleteSession={core.deleteSession}
              messages={core.messages}
              sending={core.agentSending}
              error={core.agentError}
              onSend={core.sendToOris}
              onStop={core.stopOris}
              onUsePrompt={(text) => { setReuseJob({ prompt: text, _nonce: Date.now() }); setPage("create"); }}
              jobs={core.jobs}
              compact
            />
          </div>
        </motion.aside>
      )}
      </AnimatePresence>

      <nav className="mobile-tabbar" aria-label="Primary navigation">
        {NAV_ITEMS.map((item) => (
          <button
            key={item.key}
            type="button"
            className={page === item.key ? "active" : ""}
            aria-current={page === item.key ? "page" : undefined}
            onClick={() => setPage(item.key)}
          >
            {item.icon}
            <span>{item.label}</span>
          </button>
        ))}
      </nav>

      <Modal
        title="Keyboard shortcuts"
        open={shortcutsOpen}
        onCancel={() => setShortcutsOpen(false)}
        footer={null}
        width={360}
      >
        <table className="wv-shortcuts">
          <tbody>
            {[
              ["1", "Oris (copilot hub)"],
              ["2", "Create video"],
              ["3", "Jobs"],
              ["4", "Gallery"],
              ["5", "Flow (blocks)"],
              ["6", "Setup"],
              ["?", "Toggle this sheet"],
            ].map(([k, label]) => (
              <tr key={k}>
                <td><kbd>{k}</kbd></td>
                <td>{label}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginTop: 12, marginBottom: 0 }}>
          Shortcuts are off while you type in a field.
        </Typography.Paragraph>
      </Modal>
    </div>
  );
}
