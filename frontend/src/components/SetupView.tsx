import React, { useEffect, useRef, useState } from "react";
import {
  Alert, Button, Card, Form, Input, Popconfirm, Select, Space, Tag, Typography,
} from "antd";
import { ApiOutlined, SendOutlined } from "@ant-design/icons";
import { CopyButton } from "./ui";
import { api } from "../api";
import BillingCard from "./BillingCard";
import AccountCard from "./AccountCard";
import AdminView from "./AdminView";
import type { BridgeResult, LlmResult } from "../store/useAntwanCore";
import type { Credentials, PipelineBundleStatus } from "../types";

const { Paragraph } = Typography;

function CopyUrlButton({ value, label }: { value: string; label: string }) {
  // Shared CopyButton: an async clipboard write with real failure feedback
  // (the previous optional-chained version threw silently when the
  // Clipboard API was unavailable).
  return (
    <CopyButton
      iconOnly
      type="text"
      text={value.trim()}
      label={`Copy ${label}`}
      successText={`${label} copied`}
    />
  );
}

interface SetupViewProps {
  credStatus: Credentials | null;
  instanceId?: string;
  onSwitchInstance: (id: string) => void;
  apiKey?: string;
  authRequired?: boolean;
  onSaveApiKey: (key: string) => void;
  onSave: (payload: Record<string, unknown>) => void | Promise<boolean | void>;
  onTestBridge: () => void;
  onTestLlm?: () => void;
  llmTesting?: boolean;
  llmResult?: LlmResult | null;
  onSendTestJob: () => void;
  saving: boolean;
  testing: boolean;
  testResult: BridgeResult | null;
}

const COLAB_URL =
  "https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/133b792d-wangp/colab/WanGP_Colab.ipynb";

export default function SetupView({
  credStatus,
  instanceId = "default",
  onSwitchInstance,
  apiKey = "",
  authRequired = false,
  onSaveApiKey,
  onSave,
  onTestBridge,
  onTestLlm,
  llmTesting = false,
  llmResult = null,
  onSendTestJob,
  saving,
  testing,
  testResult,
}: SetupViewProps) {
  const [mode, setMode] = useState("colab");
  const [colabUrl, setColabUrl] = useState("");
  const [colabToken, setColabToken] = useState("");
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [llmFallbackModel, setLlmFallbackModel] = useState("");
  const [llmKey, setLlmKey] = useState("");
  const [telaVramBudget, setTelaVramBudget] = useState("");
  const [accessKey, setAccessKey] = useState(apiKey);
  const [draftInstance, setDraftInstance] = useState(instanceId);
  const [bundleUrl, setBundleUrl] = useState("");
  const [bundleStatus, setBundleStatus] = useState<PipelineBundleStatus | null>(null);
  const [bundleError, setBundleError] = useState("");
  const [bridgeTestSig, setBridgeTestSig] = useState<string | null>(null);
  const [llmTestSig, setLlmTestSig] = useState<string | null>(null);
  const bundleRunning = bundleStatus?.state === "running";

  useEffect(() => { setAccessKey(apiKey); }, [apiKey]);
  useEffect(() => { setDraftInstance(instanceId); }, [instanceId]);

  // Seed the form once per mount from the server status. Seeding on every
  // refetch would clobber in-progress edits; truthy-only seeding would
  // resurrect values the server has since cleared. (Navigating away and
  // back remounts this view, which re-seeds fresh.)
  const seededRef = useRef(false);
  useEffect(() => {
    if (!credStatus || seededRef.current) return;
    seededRef.current = true;
    if (credStatus.mode) setMode(credStatus.mode);
    setColabUrl(credStatus.colab_url || "");
    setLlmBaseUrl(credStatus.llm_base_url || "");
    setLlmModel(credStatus.llm_model || "");
    setLlmFallbackModel(credStatus.llm_fallback_model || "");
    setTelaVramBudget(credStatus.tela_vram_budget || "");
  }, [credStatus]);

  // Load any previous bundle-install result once. A failure here is not
  // fatal (no access key entered yet, older server) — clicking Install
  // surfaces the real error.
  useEffect(() => {
    let cancelled = false;
    api.pipelineBundleStatus()
      .then((status) => { if (!cancelled) setBundleStatus(status); })
      .catch(() => { /* surfaced on Install click */ });
    return () => { cancelled = true; };
  }, []);

  // Poll while an install runs on the server; cleaned up when it finishes
  // or the view unmounts.
  useEffect(() => {
    if (!bundleRunning) return undefined;
    const timer = setInterval(() => {
      api.pipelineBundleStatus().then(setBundleStatus).catch(() => { /* keep polling */ });
    }, 2000);
    return () => clearInterval(timer);
  }, [bundleRunning]);

  const handleInstallBundle = async () => {
    setBundleError("");
    try {
      setBundleStatus(await api.pipelineBundleInstall(bundleUrl.trim() || undefined));
    } catch (err) {
      setBundleError(err instanceof Error ? err.message : String(err));
      // Refresh from the server anyway: a double-click may have hit the
      // single-flight guard while an install is already running.
      try { setBundleStatus(await api.pipelineBundleStatus()); } catch { /* keep the error above */ }
    }
  };

  // Signatures of what a test actually probed. Secrets are blanked in the
  // post-save signature: saving clears the password fields and the server
  // keeps the saved secret, so "" is the honest effective value.
  const bridgeSig = (token: string) => JSON.stringify({ m: mode, u: colabUrl.trim(), t: token });
  const llmSig = (key: string) => JSON.stringify({
    b: llmBaseUrl.trim(), m: llmModel.trim(), f: llmFallbackModel.trim(), k: key,
  });

  const handleSave = async (): Promise<boolean> => {
    const payload: Record<string, unknown> = {
      mode,
      colab_url: colabUrl.trim(),
      llm_base_url: llmBaseUrl.trim(),
      llm_model: llmModel.trim(),
      llm_fallback_model: llmFallbackModel.trim(),
      tela_vram_budget: telaVramBudget.trim(),
    };
    if (colabToken.trim()) payload.colab_token = colabToken.trim();
    if (llmKey.trim()) payload.llm_api_key = llmKey.trim();
    const ok = (await onSave(payload)) !== false;
    if (ok) {
      setColabToken("");  // saved server-side; don't leave secrets in the form
      setLlmKey("");
    }
    return ok;
  };

  // The test buttons probe the *saved* server config, so save first:
  // testing unsaved edits would verdict the old values while looking current.
  const handleTestBridge = async () => {
    if (!(await handleSave())) return;
    setBridgeTestSig(bridgeSig(""));
    onTestBridge();
  };
  const handleTestLlm = async () => {
    if (!onTestLlm || !(await handleSave())) return;
    setLlmTestSig(llmSig(""));
    onTestLlm();
  };
  const bridgeStale = Boolean(testResult && bridgeTestSig !== bridgeSig(colabToken.trim()));
  const llmStale = Boolean(llmResult && llmTestSig !== llmSig(llmKey.trim()));

  const applyOllamaPreset = () => {
    setLlmBaseUrl("http://127.0.0.1:11434/v1");
    setLlmModel("llama3.1");
    setLlmKey("");
  };

  const gpuConnected = credStatus?.colab_url_set && credStatus?.colab_token_set;

  return (
    <div className="wv-setup-wrap">
      <Card
        title="Connect GPU & Oris"
        extra={
          <Space wrap>
            <Tag color={gpuConnected ? "green" : "default"}>
              {mode === "colab"
                ? (gpuConnected ? "GPU connected" : "GPU not connected")
                : `mode: ${mode}`}
            </Tag>
            <Tag color={credStatus?.llm_model ? "blue" : "default"}>
              {credStatus?.llm_model ? `Oris: ${credStatus.llm_model}` : "Oris AI optional"}
            </Tag>
          </Space>
        }
      >
        <Paragraph type="secondary">
          1. Run the Colab notebook &nbsp;→&nbsp; 2. Paste the URL &amp; token below &nbsp;→&nbsp; 3. Save &amp; test.
        </Paragraph>
        <Button href={COLAB_URL} target="_blank" rel="noreferrer" style={{ marginBottom: 16 }}>
          Open Colab notebook ↗
        </Button>

        <Form layout="vertical">
          <Form.Item label="Pipeline mode">
            <Select
              value={mode}
              onChange={setMode}
              options={[
                { value: "colab", label: "Colab GPU bridge (default)" },
                { value: "cli", label: "Local WanGP CLI (needs GPU)" },
                { value: "api", label: "Local WanGP API (needs GPU)" },
                { value: "tela", label: "tela MiniMax-H3 (low VRAM; needs tela binary)" },
              ]}
            />
          </Form.Item>
          <Form.Item label="Colab bridge URL">
            <Input
              value={colabUrl}
              onChange={(e) => setColabUrl(e.target.value)}
              placeholder="https://wangp-colab.your-tailnet.ts.net"
              addonAfter={<CopyUrlButton value={colabUrl} label="bridge URL" />}
            />
          </Form.Item>
          <Form.Item label="tela VRAM budget (tela mode only)">
            <Input
              value={telaVramBudget}
              onChange={(e) => setTelaVramBudget(e.target.value)}
              placeholder="Passed through to tela --vram-budget (blank = tela default)"
            />
          </Form.Item>
          <Form.Item label="Colab bridge token">
            <Input.Password
              value={colabToken}
              onChange={(e) => setColabToken(e.target.value)}
              placeholder={credStatus?.colab_token_set ? "•••• saved — leave blank to keep" : "Paste token from notebook"}
            />
            {credStatus?.colab_token_set && !colabToken.trim() && (
              <Popconfirm
                title="Remove the saved bridge token?"
                description="Jobs will stop reaching the bridge until a new token is saved."
                okText="Remove"
                okButtonProps={{ danger: true }}
                cancelText="Keep"
                onConfirm={() => void onSave({ clear_colab_token: true })}
              >
                <Button type="link" danger size="small" style={{ paddingLeft: 0 }}>Remove saved token</Button>
              </Popconfirm>
            )}
          </Form.Item>
          <Form.Item label="Oris AI base URL (optional)">
            <Input
              value={llmBaseUrl}
              onChange={(e) => setLlmBaseUrl(e.target.value)}
              placeholder="http://127.0.0.1:11434/v1"
              addonAfter={<CopyUrlButton value={llmBaseUrl} label="Oris AI URL" />}
            />
          </Form.Item>
          <Form.Item label="Oris AI model (optional)">
            <Input
              value={llmModel}
              onChange={(e) => setLlmModel(e.target.value)}
              placeholder="llama3.1"
            />
          </Form.Item>
          <Form.Item label="Oris fallback model (optional)">
            <Input
              value={llmFallbackModel}
              onChange={(e) => setLlmFallbackModel(e.target.value)}
              placeholder="gpt-4o-mini"
            />
          </Form.Item>
          <Form.Item label="Oris API key (leave blank for Ollama)">
            <Input.Password
              value={llmKey}
              onChange={(e) => setLlmKey(e.target.value)}
              placeholder={credStatus?.llm_key_set ? "•••• saved — leave blank to keep" : "optional"}
            />
            {credStatus?.llm_key_set && !llmKey.trim() && (
              <Popconfirm
                title="Remove the saved Oris API key?"
                description="Oris thinks through this model — until one is configured, chat replies with setup help and runs nothing."
                okText="Remove"
                okButtonProps={{ danger: true }}
                cancelText="Keep"
                onConfirm={() => void onSave({ clear_llm_key: true })}
              >
                <Button type="link" danger size="small" style={{ paddingLeft: 0 }}>Remove saved key</Button>
              </Popconfirm>
            )}
          </Form.Item>

          <Space wrap>
            <Button type="primary" icon={<SendOutlined />} loading={saving} disabled={saving} onClick={() => void handleSave()}>
              Save
            </Button>
            <Button icon={<ApiOutlined />} loading={testing} disabled={testing} onClick={() => void handleTestBridge()}>
              Test Colab bridge
            </Button>
            {onTestLlm && (
              <Button icon={<ApiOutlined />} loading={llmTesting} disabled={llmTesting} onClick={() => void handleTestLlm()}>
                Test LLM
              </Button>
            )}
            {onSendTestJob && (
              <Button disabled={saving || testing} onClick={onSendTestJob}>Send test job</Button>
            )}
            <Button onClick={applyOllamaPreset}>Use Ollama preset (no key)</Button>
          </Space>
        </Form>

        {llmResult && !llmStale && (
          <Alert
            style={{ marginTop: 14 }}
            type={llmResult.ok ? "success" : "error"}
            showIcon
            message={llmResult.ok ? "Oris LLM answered" : "Oris LLM check failed"}
            description={llmResult.detail || ""}
          />
        )}
        {llmStale && (
          <Alert
            style={{ marginTop: 14 }}
            type="warning"
            showIcon
            message="LLM result is stale"
            description="Oris AI settings changed since that test ran. Save & test again."
          />
        )}

        {testResult && !bridgeStale && (
          <Alert
            style={{ marginTop: 14 }}
            type={testResult.ok ? "success" : "error"}
            showIcon
            message={testResult.ok ? "Colab bridge reachable" : "Bridge test failed"}
            description={testResult.detail || JSON.stringify(testResult)}
          />
        )}
        {bridgeStale && (
          <Alert
            style={{ marginTop: 14 }}
            type="warning"
            showIcon
            message="Bridge result is stale"
            description="Bridge settings changed since that test ran. Save & test again."
          />
        )}
      </Card>

      <Card title="Pipeline bundle (single download)" style={{ marginTop: 16 }}>
        <Paragraph type="secondary" style={{ marginBottom: 12 }}>
          One click downloads, verifies and extracts the whole GPU pipeline
          (bridge, runner, WanGP, pinned deps) onto this server. Then run the
          one install command it shows — here or on the GPU machine.
        </Paragraph>
        <Space.Compact style={{ width: "100%" }}>
          <Input
            aria-label="Pipeline bundle URL"
            value={bundleUrl}
            onChange={(e) => setBundleUrl(e.target.value)}
            onPressEnter={handleInstallBundle}
            disabled={bundleRunning}
            placeholder="Bundle URL (blank = server PIPELINE_BUNDLE_URL)"
          />
          <Button type="primary" loading={bundleRunning} disabled={bundleRunning} onClick={handleInstallBundle}>
            Install pipeline bundle
          </Button>
        </Space.Compact>
        {bundleError && (
          <Alert style={{ marginTop: 14 }} type="error" showIcon message="Bundle install request failed" description={bundleError} />
        )}
        {bundleStatus?.state === "running" && (
          <Alert style={{ marginTop: 14 }} type="info" showIcon message="Installing pipeline bundle…" description={bundleStatus.message || "Downloading and verifying…"} />
        )}
        {bundleStatus?.state === "failed" && (
          <Alert style={{ marginTop: 14 }} type="error" showIcon message="Pipeline bundle install failed" description={bundleStatus.message} />
        )}
        {bundleStatus?.state === "succeeded" && bundleStatus.result && (
          <Alert
            style={{ marginTop: 14 }}
            type="success"
            showIcon
            message={`Pipeline bundle ready — ${bundleStatus.result.files} files verified`}
            description={(
              <>
                <div>WanGP: <code>{bundleStatus.result.wangp_root || "(see bundle dir)"}</code></div>
                <div style={{ marginTop: 6 }}>
                  Consolidated install command: <code>{bundleStatus.result.install_command}</code>{" "}
                  <CopyButton iconOnly type="text" text={bundleStatus.result.install_command} label="Copy install command" successText="Install command copied" />
                </div>
              </>
            )}
          />
        )}
      </Card>

      {onSaveApiKey && (
        <Card
          title="App access key"
          style={{ marginTop: 16 }}
          extra={<Tag color={authRequired ? "orange" : "default"}>{authRequired ? "Auth required" : "Open"}</Tag>}
        >
          <Paragraph type="secondary" style={{ marginBottom: 12 }}>
            If the server sets <code>WANGP_API_KEY</code>, enter it here. Stored locally in your browser and sent as <code>X-API-Key</code>.
          </Paragraph>
          {onSwitchInstance && (
            <Space.Compact style={{ width: "100%", marginBottom: 12 }}>
              <Input
                value={draftInstance}
                onChange={(e) => setDraftInstance(e.target.value)}
                placeholder="Instance name (e.g. default, client-a)"
              />
              <Button onClick={() => onSwitchInstance(draftInstance)}>Switch instance</Button>
            </Space.Compact>
          )}
          <Space.Compact style={{ width: "100%" }}>
            <Input.Password
              value={accessKey}
              onChange={(e) => setAccessKey(e.target.value)}
              placeholder="Enter server access key"
            />
            <Button type="primary" onClick={() => onSaveApiKey(accessKey)}>Save key</Button>
            {apiKey && <Button onClick={() => onSaveApiKey("")}>Clear</Button>}
          </Space.Compact>
        </Card>
      )}
      <BillingCard />
      <AccountCard />
      <AdminView />
    </div>
  );
}
