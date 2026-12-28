import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  App as AntApp, Button, Layout, Space, Tabs, Tag, Typography,
} from "antd";
import {
  AppstoreOutlined, PlusOutlined, RobotOutlined,
  SettingOutlined, UnorderedListOutlined,
} from "@ant-design/icons";
import { api } from "./api";
import CreateView from "./components/CreateView";
import JobsView from "./components/JobsView";
import GalleryView from "./components/GalleryView";
import OrisView from "./components/OrisView";
import SetupView from "./components/SetupView";

const { Header, Content } = Layout;
const { Text } = Typography;

export default function App() {
  const { message } = AntApp.useApp();

  const [page, setPage] = useState("create");
  const [health, setHealth] = useState(null);
  const [credStatus, setCredStatus] = useState(null);
  const [models, setModels] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [jobs, setJobs] = useState([]);

  // Create state
  const [submitting, setSubmitting] = useState(false);
  const [validating, setValidating] = useState(false);
  const [formError, setFormError] = useState("");
  const [wangpResult, setWangpResult] = useState(null);

  // Setup state
  const [credSaving, setCredSaving] = useState(false);
  const [bridgeTesting, setBridgeTesting] = useState(false);
  const [bridgeResult, setBridgeResult] = useState(null);

  // Oris state
  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [agentSending, setAgentSending] = useState(false);
  const [agentError, setAgentError] = useState("");
  const streamAbortRef = useRef(null);

  const loadHealth = useCallback(async () => {
    try { setHealth(await api.health()); } catch { /* ignore */ }
  }, []);

  const loadCredentials = useCallback(async () => {
    try { setCredStatus(await api.credentials()); } catch { /* ignore */ }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      const data = await api.jobs(200);
      setJobs(Array.isArray(data) ? data : data?.jobs || []);
    } catch { /* ignore */ }
  }, []);

  const loadModels = useCallback(async () => {
    try {
      const data = await api.models();
      setModels(Array.isArray(data) ? data : data?.models || []);
    } catch { /* ignore */ }
  }, []);

  const loadTemplates = useCallback(async () => {
    try {
      const data = await api.templates();
      setTemplates(Array.isArray(data) ? data : data?.templates || []);
    } catch { /* ignore */ }
  }, []);

  const loadSessions = useCallback(async () => {
    try {
      const data = await api.sessions();
      const list = Array.isArray(data) ? data : data?.sessions || [];
      setSessions(list);
      if (!sessionId && list.length > 0) setSessionId(list[0].id);
    } catch { /* ignore */ }
  }, [sessionId]);

  useEffect(() => {
    loadHealth();
    loadCredentials();
    loadModels();
    loadTemplates();
    loadJobs();
    loadSessions();
  }, [loadHealth, loadCredentials, loadModels, loadTemplates, loadJobs, loadSessions]);

  // Poll health & jobs while on Jobs or when something is active
  useEffect(() => {
    const id = setInterval(() => {
      loadHealth();
      loadJobs();
    }, 5000);
    return () => clearInterval(id);
  }, [loadHealth, loadJobs]);

  useEffect(() => {
    if (!sessionId) { setMessages([]); return; }
    api.session(sessionId)
      .then((data) => setMessages(data?.messages || []))
      .catch(() => setMessages([]));
  }, [sessionId]);

  const handleSubmitJob = async (formData) => {
    setFormError("");
    setSubmitting(true);
    try {
      await api.createJob(formData);
      message.success("Video queued");
      await loadJobs();
      setPage("jobs");
    } catch (err) {
      setFormError(err.message || "Failed to create job");
    } finally {
      setSubmitting(false);
    }
  };

  const handleValidate = async (formData) => {
    setFormError("");
    setWangpResult(null);
    setValidating(true);
    try {
      setWangpResult(await api.validateWangp(formData));
    } catch (err) {
      setFormError(err.message || "Validation failed");
    } finally {
      setValidating(false);
    }
  };

  const handleCancelJob = async (id) => {
    try { await api.cancelJob(id); message.info("Cancelled"); loadJobs(); }
    catch (err) { message.error(err.message); }
  };

  const handleRetryJob = async (id) => {
    try { await api.retryJob(id); message.success("Queued retry"); loadJobs(); }
    catch (err) { message.error(err.message); }
  };

  const handleDeleteJob = async (id) => {
    try { await api.deleteJob(id); message.success("Deleted"); loadJobs(); }
    catch (err) { message.error(err.message); }
  };

  const handleSaveCredentials = async (payload) => {
    setCredSaving(true);
    try {
      await api.saveCredentials(payload);
      message.success("Saved and applied");
      loadHealth();
      loadCredentials();
    } catch (err) {
      message.error(err.message || "Failed to save");
    } finally {
      setCredSaving(false);
    }
  };

  const handleTestBridge = async () => {
    setBridgeTesting(true);
    setBridgeResult(null);
    try {
      setBridgeResult(await api.testColabBridge());
    } catch (err) {
      setBridgeResult({ ok: false, detail: err.message });
    } finally {
      setBridgeTesting(false);
    }
  };

  const handleNewSession = async () => {
    try {
      const s = await api.createSession("New chat");
      await loadSessions();
      if (s?.id) setSessionId(s.id);
    } catch (err) {
      setAgentError(err.message);
    }
  };

  const handleDeleteSession = async () => {
    if (!sessionId) return;
    try {
      await api.deleteSession(sessionId);
      setSessionId(null);
      setMessages([]);
      loadSessions();
    } catch (err) {
      setAgentError(err.message);
    }
  };

  const handleSendToOris = async (text, profile) => {
    setAgentError("");
    let sid = sessionId;
    if (!sid) {
      try {
        const s = await api.createSession(text.slice(0, 40));
        sid = s.id;
        setSessionId(sid);
        loadSessions();
      } catch (err) {
        setAgentError(err.message);
        return;
      }
    }

    const userMsg = { id: `u-${Date.now()}`, role: "user", content: text };
    const assistantId = `a-${Date.now()}`;
    setMessages((prev) => [...prev, userMsg, { id: assistantId, role: "assistant", content: "" }]);
    setAgentSending(true);

    const ctrl = new AbortController();
    streamAbortRef.current = ctrl;

    try {
      const fd = new FormData();
      fd.append("message", text);
      fd.append("session_id", sid);
      fd.append("agent_profile", profile || "general");

      const res = await fetch("/api/oris/chat/stream", {
        method: "POST",
        body: fd,
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(await res.text());

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() || "";
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const raw = line.slice(5).trim();
          if (!raw) continue;
          try {
            const evt = JSON.parse(raw);
            if (evt.type === "final" && evt.reply) {
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, content: evt.reply } : m))
              );
            } else if (evt.type === "error" && evt.message) {
              setAgentError(evt.message);
            }
          } catch { /* ignore malformed chunk */ }
        }
      }
      loadJobs();
    } catch (err) {
      if (err.name !== "AbortError") setAgentError(err.message || "Chat error");
    } finally {
      setAgentSending(false);
      streamAbortRef.current = null;
    }
  };

  const runningCount = jobs.filter((j) => j.status === "running").length;
  const queuedCount = jobs.filter((j) => j.status === "queued").length;

  const tabItems = [
    {
      key: "create",
      icon: <PlusOutlined />,
      label: "Create",
      children: (
        <CreateView
          health={health}
          credStatus={credStatus}
          models={models}
          templates={templates}
          onGoSetup={() => setPage("setup")}
          onSubmit={handleSubmitJob}
          onValidate={handleValidate}
          submitting={submitting}
          validating={validating}
          formError={formError}
          wangpResult={wangpResult}
        />
      ),
    },
    {
      key: "jobs",
      icon: <UnorderedListOutlined />,
      label: runningCount > 0 ? `Jobs (${runningCount})` : "Jobs",
      children: (
        <JobsView
          jobs={jobs}
          onRefresh={loadJobs}
          onCancel={handleCancelJob}
          onRetry={handleRetryJob}
          onDelete={handleDeleteJob}
          onGoCreate={() => setPage("create")}
        />
      ),
    },
    {
      key: "gallery",
      icon: <AppstoreOutlined />,
      label: "Gallery",
      children: <GalleryView jobs={jobs} onGoCreate={() => setPage("create")} />,
    },
    {
      key: "oris",
      icon: <RobotOutlined />,
      label: "Oris",
      children: (
        <OrisView
          sessions={sessions}
          sessionId={sessionId}
          onSelectSession={setSessionId}
          onNewSession={handleNewSession}
          onDeleteSession={handleDeleteSession}
          messages={messages}
          sending={agentSending}
          error={agentError}
          onSend={handleSendToOris}
          onStop={() => streamAbortRef.current?.abort()}
        />
      ),
    },
    {
      key: "setup",
      icon: <SettingOutlined />,
      label: "Setup",
      children: (
        <SetupView
          credStatus={credStatus}
          onSave={handleSaveCredentials}
          onTestBridge={handleTestBridge}
          saving={credSaving}
          testing={bridgeTesting}
          testResult={bridgeResult}
        />
      ),
    },
  ];

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <div className="app-header-inner">
          <div className="brand">
            <span className="brand-mark">A</span>
            <div>
              <div className="brand-title">Antwan</div>
              <div className="brand-sub">AI video studio</div>
            </div>
          </div>

          <Space className="header-actions" size="small">
            <Tag className="status-pill" color={health?.mode === "colab" ? "blue" : "default"}>
              {health?.mode === "colab" ? "Colab GPU · AI" : "WanGP · AI"}
            </Tag>
            <Button className="header-ask-btn" icon={<RobotOutlined />} onClick={() => setPage("oris")}>
              Ask Oris
            </Button>
          </Space>
        </div>
        <div className="console-strip">
          <div className="console-strip-inner">
            <span>
              ~/antwan$ pipeline={health?.mode || "…"} · {runningCount} running · {queuedCount} queued · wangp {health ? (health.wangp_found ? "ready" : "not found") : "…"}
            </span>
            <span className="console-strip-right">
              antwan studio<span className="console-cursor" />
            </span>
          </div>
        </div>
      </Header>

      <Content className="app-content">
        <div className="page-wrap">
          <Tabs
            className="page-tabs"
            activeKey={page}
            onChange={setPage}
            size="large"
            items={tabItems}
          />
        </div>
      </Content>

      <nav className="mobile-tabbar" aria-label="Primary navigation">
        {tabItems.map((tab) => (
          <button
            key={tab.key}
            type="button"
            className={page === tab.key ? "active" : ""}
            onClick={() => setPage(tab.key)}
          >
            {tab.icon}
            <span>{tab.label}</span>
          </button>
        ))}
      </nav>
    </Layout>
  );
}
