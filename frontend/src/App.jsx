import React, { useEffect, useState } from "react";
import { App as AntApp, Button, Layout, Space, Tabs, Tag } from "antd";
import {
  AppstoreOutlined, PlusOutlined, RobotOutlined,
  SettingOutlined, UnorderedListOutlined,
} from "@ant-design/icons";
import { useAntwanCore } from "./store/useAntwanCore";
import CreateView from "./components/CreateView";
import JobsView from "./components/JobsView";
import GalleryView from "./components/GalleryView";
import OrisView from "./components/OrisView";
import SetupView from "./components/SetupView";

const { Header, Content } = Layout;

export default function App() {
  const { message } = AntApp.useApp();
  const [page, setPage] = useState("create");
  const [reuseJob, setReuseJob] = useState(null);
  const core = useAntwanCore(message);

  useEffect(() => {
    const map = { "1": "create", "2": "jobs", "3": "gallery", "4": "oris", "5": "setup" };
    const onKey = (e) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const tag = e.target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable) return;
      if (map[e.key]) {
        e.preventDefault();
        setPage(map[e.key]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleCreateSubmit = async (formData) => {
    const ok = await core.submitJob(formData);
    if (ok) setPage("jobs");
  };

  const tabItems = [
    {
      key: "create",
      icon: <PlusOutlined />,
      label: "Create",
      children: (
        <CreateView
          health={core.health}
          credStatus={core.credStatus}
          models={core.models}
          templates={core.templates}
          onGoSetup={() => setPage("setup")}
          onSubmit={handleCreateSubmit}
          onValidate={core.validateJob}
          submitting={core.submitting}
          validating={core.validating}
          formError={core.formError}
          wangpResult={core.wangpResult}
          reuseJob={reuseJob}
        />
      ),
    },
    {
      key: "jobs",
      icon: <UnorderedListOutlined />,
      label: core.runningCount > 0 ? `Jobs (${core.runningCount})` : "Jobs",
      children: (
        <JobsView
          jobs={core.jobs}
          onRefresh={core.loadJobs}
          onCancel={core.cancelJob}
          onRetry={core.retryJob}
          onDelete={core.deleteJob}
          onReuse={(job) => { setReuseJob({ ...job, _nonce: Date.now() }); setPage("create"); }}
          onGoCreate={() => setPage("create")}
        />
      ),
    },
    {
      key: "gallery",
      icon: <AppstoreOutlined />,
      label: "Gallery",
      children: <GalleryView jobs={core.jobs} onGoCreate={() => setPage("create")} />,
    },
    {
      key: "oris",
      icon: <RobotOutlined />,
      label: "Oris",
      children: (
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
        />
      ),
    },
    {
      key: "setup",
      icon: <SettingOutlined />,
      label: "Setup",
      children: (
        <SetupView
          credStatus={core.credStatus}
          onSave={core.saveCredentials}
          onTestBridge={core.testBridge}
          saving={core.credSaving}
          testing={core.bridgeTesting}
          testResult={core.bridgeResult}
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
            <Tag className="status-pill" color={core.health?.mode === "colab" ? "blue" : "default"}>
              {core.health?.mode === "colab" ? "Colab GPU · AI" : "WanGP · AI"}
            </Tag>
            <Button className="header-ask-btn" icon={<RobotOutlined />} onClick={() => setPage("oris")}>
              Ask Oris
            </Button>
          </Space>
        </div>
        <div className="console-strip">
          <div className="console-strip-inner">
            <span>
              ~/antwan$ pipeline={core.health?.mode || "…"} · {core.runningCount} running · {core.queuedCount} queued · wangp {core.health ? (core.health.wangp_found ? "ready" : "not found") : "…"}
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
