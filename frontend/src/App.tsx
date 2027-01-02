import React, { useCallback, useEffect, useRef, useState } from "react";
import { App as AntApp, Badge, Modal, Typography } from "antd";
import { AnimatePresence, motion } from "framer-motion";
import { Bot, CircleHelp, LayoutGrid, ListVideo, LogOut, Plus, Settings, Workflow } from "lucide-react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router";
import { useAntwanCore } from "./store/useAntwanCore";
import type { Job, User } from "./types";
import { API_ERROR_EVENT, AUTH_REQUIRED_EVENT, ApiError, api, friendlyError, getToken, setToken } from "./api";
import { ThemeToggle } from "./theme";
import CreateView from "./components/CreateView";
import JobsView from "./components/JobsView";
import GalleryView from "./components/GalleryView";
import OrisView from "./components/OrisView";
import SetupView from "./components/SetupView";
import NodesView from "./components/NodesView";
import LoginView from "./components/LoginView";
import ResetPasswordView from "./components/ResetPasswordView";
import VerifyEmailView from "./components/VerifyEmailView";
import ShowcaseView from "./components/ShowcaseView";
import ShowcaseWall from "./components/ShowcaseWall";
import PricingView from "./components/PricingView";
import ModelsView from "./components/ModelsView";
import ModelView from "./components/ModelView";

/** A job (or a prompt from Oris) loaded into Create; _nonce re-fires the prefill. */
type ReuseJob = Partial<Job> & { _nonce?: number };

interface NavItem {
  key: string;
  path: string;
  label: string;
  icon: React.ReactNode;
  title: string;
}

const NAV_ITEMS: NavItem[] = [
  { key: "oris", path: "/oris", label: "Oris", icon: <Bot size={16} />, title: "Oris — Studio Agent" },
  { key: "create", path: "/create", label: "Create", icon: <Plus size={16} />, title: "Create video" },
  { key: "jobs", path: "/jobs", label: "Jobs", icon: <ListVideo size={16} />, title: "Jobs queue" },
  { key: "gallery", path: "/gallery", label: "Gallery", icon: <LayoutGrid size={16} />, title: "Gallery" },
  { key: "nodes", path: "/flow", label: "Flow", icon: <Workflow size={16} />, title: "Flow" },
  { key: "setup", path: "/setup", label: "Setup", icon: <Settings size={16} />, title: "Setup & GPU" },
];

/** Number keys 1-6 jump to a page, in nav order. */
const SHORTCUT_PATHS: Record<string, string> = {
  "1": "/oris", "2": "/create", "3": "/jobs", "4": "/gallery", "5": "/flow", "6": "/setup",
};

/** The nav item whose path matches the URL; unknown paths land on Oris. */
function navForPath(pathname: string): NavItem {
  return NAV_ITEMS.find((n) => pathname === n.path || pathname.startsWith(`${n.path}/`)) || NAV_ITEMS[0];
}

export default function App() {
  const { message } = AntApp.useApp();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const activeNav = navForPath(pathname);

  // One place that explains API failures: a missing key sends you to Setup,
  // and any other failure shows once (keyed, so a repeat updates the same toast).
  useEffect(() => {
    const onAuth = () => {
      if (saasRequiredRef.current) {
        setCurrentUser(null);
        return;
      }
      message.warning({ key: "auth", content: "This studio needs an access key. Add it in Setup.", duration: 5 });
      if (!pathname.startsWith("/setup")) navigate("/setup");
    };
    const onError = (evt: Event) => {
      const err = (evt as CustomEvent<unknown>).detail;
      if (err instanceof ApiError && err.status === 401) return;
      const key = err instanceof ApiError ? err.code : "error";
      message.error({ key, content: friendlyError(err), duration: 4 });
    };
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuth);
    window.addEventListener(API_ERROR_EVENT, onError);
    return () => {
      window.removeEventListener(AUTH_REQUIRED_EVENT, onAuth);
      window.removeEventListener(API_ERROR_EVENT, onError);
    };
  }, [message, navigate, pathname]);
  const page = activeNav.key;
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [reuseJob, setReuseJob] = useState<ReuseJob | null>(null);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const core = useAntwanCore(message);

  // SaaS gate: active only when the backend requires user accounts
  // (ANTWAN_REQUIRE_AUTH=1, reported by /api/health). Default installs
  // never set saasRequired, so the shell below is unchanged for them.
  const [saasRequired, setSaasRequired] = useState(false);
  const [currentUser, setCurrentUser] = useState<User | null>(null);
  const saasRequiredRef = useRef(false);
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const health = await api.health();
        if (!alive || !health.user_auth_required) return;
        saasRequiredRef.current = true;
        setSaasRequired(true);
        if (getToken()) {
          try {
            const me = await api.me();
            if (alive) setCurrentUser(me.user);
          } catch {
            if (alive) { setToken(null); setCurrentUser(null); }
          }
        }
      } catch { /* health failures surface via the core store; auth off by default */ }
    })();
    return () => { alive = false; };
  }, []);

  const signOut = async () => {
    try { await api.logout(); } catch { /* stateless token: discard regardless */ }
    setToken(null);
    setCurrentUser(null);
  };

  // Reuse-a-job prefill is one-shot: a monotonic nonce (not the clock, which
  // can repeat within a millisecond) re-fires it, Create clears it once
  // consumed so a later visit to Create does not resurrect an old prompt,
  // and landing in Create closes the copilot overlay that would cover it.
  const reuseSeqRef = useRef(0);
  const clearReuseJob = useCallback(() => setReuseJob(null), []);
  const queueReuse = (patch: Partial<Job>) => {
    reuseSeqRef.current += 1;
    setReuseJob({ ...patch, _nonce: reuseSeqRef.current });
    setCopilotOpen(false);
    navigate("/create");
  };

  useEffect(() => {
    const map = SHORTCUT_PATHS;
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
      if (shortcutsOpen) return;  // sheet is open: digits belong to it ("?" closes)
      if (map[e.key]) {
        e.preventDefault();
        navigate(map[e.key]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate, shortcutsOpen]);

  const handleCreateSubmit = async (formData: FormData) => {
    const ok = await core.submitJob(formData);
    if (ok) navigate("/jobs");
  };

  if (pathname === "/reset-password") {
    return <ResetPasswordView />;
  }

  if (pathname === "/verify-email") {
    return <VerifyEmailView />;
  }

  if (pathname === "/pricing") {
    return <PricingView />;
  }

  if (pathname === "/showcase") {
    return <ShowcaseWall />;
  }

  if (pathname.startsWith("/s/")) {
    return <ShowcaseView jobId={decodeURIComponent(pathname.slice(3))} />;
  }

  if (pathname === "/models") {
    return <ModelsView />;
  }

  if (pathname.startsWith("/models/")) {
    return <ModelView modelType={decodeURIComponent(pathname.slice(8))} />;
  }

  if (saasRequired && !currentUser) {
    return <LoginView onSuccess={setCurrentUser} />;
  }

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
              aria-current={page === item.key ? "page" : undefined}
              onClick={() => navigate(item.path)}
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
                  onClick={() => navigate("/jobs")}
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
            onClick={() => navigate("/setup")}
          >
            <span className={`studio-dot ${core.gpuConnected ? "ok" : "warn"}`} />
            <span>
              {core.health?.mode === "colab"
                ? (core.gpuConnected ? "Colab GPU · AI" : "GPU not connected")
                : "WanGP · AI"}
            </span>
          </button>
          {currentUser && (
            <div className="studio-user-line">
              <span className="studio-user-email" title={currentUser.email}>{currentUser.email}</span>
              <button type="button" className="studio-user-signout" onClick={() => void signOut()}>
                <LogOut size={13} />
                <span>Sign out</span>
              </button>
            </div>
          )}
          <div className="studio-console-line">
            ~/antwan@{core.instanceId}$ {core.runningCount}r · {core.queuedCount}q
            {((core.health?.queue?.workers_alive ?? 0) > 1)
              ? ` · ${core.health?.queue?.workers_alive}w`
              : ""}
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
            <ThemeToggle />
            <span className="studio-meta-pill">
              {String(core.health?.mode || "colab")} · {core.health?.wangp_found ? "wangp ready" : "checking"}
            </span>
            {page !== "create" && (
              <button
                type="button"
                className="studio-copilot-toggle"
                onClick={() => navigate("/create")}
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
                aria-controls="oris-copilot-panel"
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
            key={pathname}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.16, ease: "easeOut" }}
          >
          <Routes>
            <Route path="/" element={<Navigate to="/oris" replace />} />
            <Route
              path="/oris"
              element={
                <OrisView
                  sessions={core.sessions}
                  sessionsLoading={core.sessionsLoading}
                  sessionId={core.sessionId}
                  onSelectSession={core.setSessionId}
                  onNewSession={core.newSession}
                  onDeleteSession={core.deleteSession}
                  messages={core.messages}
                  sending={core.agentSending}
                  error={core.agentError}
                  onSend={core.sendToOris}
                  onStop={core.stopOris}
                  onUsePrompt={(text) => queueReuse({ prompt: text })}
                  jobs={core.jobs}
                  input={core.draftInput}
                  onInputChange={core.setDraftInput}
                  profile={core.draftProfile}
                  onProfileChange={core.setDraftProfile}
                  files={core.draftFiles}
                  onAddFiles={core.addDraftFiles}
                  onRemoveFile={core.removeDraftFile}
                  onClearDraft={core.clearDraft}
                />
              }
            />
            <Route
              path="/create"
              element={
                <CreateView
                  health={core.health}
                  credStatus={core.credStatus}
                  models={core.models}
                  presets={core.presets}
                  templates={core.templates}
                  onGoSetup={() => navigate("/setup")}
                  onSubmit={handleCreateSubmit}
                  onValidate={core.validateJob}
                  submitting={core.submitting}
                  validating={core.validating}
                  formError={core.formError}
                  wangpResult={core.wangpResult}
                  reuseJob={reuseJob}
                  onReuseConsumed={clearReuseJob}
                  onAskOris={(text) => { setCopilotOpen(true); core.sendToOris(text, "general", []); }}
                />
              }
            />
            <Route
              path="/jobs"
              element={
                <JobsView
                  jobs={core.jobs}
                  loading={core.jobsLoading}
                  onRefresh={core.loadJobs}
                  onCancel={core.cancelJob}
                  onRetry={core.retryJob}
                  onDelete={core.deleteJob}
                  onReuse={(job) => queueReuse(job)}
                  onGoCreate={() => navigate("/create")}
                />
              }
            />
            <Route
              path="/gallery"
              element={<GalleryView jobs={core.jobs} loading={core.jobsLoading} onGoCreate={() => navigate("/create")} />}
            />
            <Route path="/flow" element={<NodesView onOpenJobs={() => navigate("/jobs")} />} />
            <Route
              path="/setup"
              element={
                <SetupView
                  credStatus={core.credStatus}
                  instanceId={core.instanceId}
                  onSwitchInstance={core.switchInstance}
                  apiKey={core.apiKey}
                  authRequired={core.authRequired}
                  onSaveApiKey={core.updateApiKey}
                  onSave={core.saveCredentials}
                  onTestBridge={core.testBridge}
                  onTestLlm={core.testLlm}
                  llmTesting={core.llmTesting}
                  llmResult={core.llmResult}
                  onSendTestJob={async () => {
                    const fd = new FormData();
                    fd.append("mode", "text_to_video");
                    fd.append("prompt", "A calm ocean wave at sunrise, slow cinematic shot");
                    fd.append("resolution", "640x360");
                    fd.append("video_length", "24");
                    fd.append("num_inference_steps", "8");
                    fd.append("seed", "42");
                    if (await core.submitJob(fd)) navigate("/jobs");
                  }}
                  saving={core.credSaving}
                  testing={core.bridgeTesting}
                  testResult={core.bridgeResult}
                />
              }
            />
            <Route path="*" element={<Navigate to="/oris" replace />} />
          </Routes>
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
          id="oris-copilot-panel"
          aria-label="Oris copilot"
        >
          <div className="studio-copilot-head">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}><Bot size={15} /> Oris</span>
            <button type="button" className="studio-copilot-close" aria-label="Close Oris" onClick={() => setCopilotOpen(false)}>×</button>
          </div>
          <div className="studio-copilot-body">
            <OrisView
              sessions={core.sessions}
              sessionsLoading={core.sessionsLoading}
              sessionId={core.sessionId}
              onSelectSession={core.setSessionId}
              onNewSession={core.newSession}
              onDeleteSession={core.deleteSession}
              messages={core.messages}
              sending={core.agentSending}
              error={core.agentError}
              onSend={core.sendToOris}
              onStop={core.stopOris}
              onUsePrompt={(text) => queueReuse({ prompt: text })}
              jobs={core.jobs}
              input={core.draftInput}
              onInputChange={core.setDraftInput}
              profile={core.draftProfile}
              onProfileChange={core.setDraftProfile}
              files={core.draftFiles}
              onAddFiles={core.addDraftFiles}
              onRemoveFile={core.removeDraftFile}
              onClearDraft={core.clearDraft}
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
            onClick={() => navigate(item.path)}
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
