import React, { useEffect, useState } from "react";
import {
  Alert, Button, Card, Form, Input, message, Select, Space, Tag, Typography,
} from "antd";
import { ApiOutlined, CopyOutlined, SendOutlined } from "@ant-design/icons";
import type { BridgeResult, LlmResult } from "../store/useAntwanCore";
import type { Credentials } from "../types";

const { Paragraph } = Typography;

function CopyUrlButton({ value, label }: { value: string; label: string }) {
  return (
    <Button
      type="text"
      size="small"
      aria-label={`Copy ${label}`}
      title={`Copy ${label}`}
      icon={<CopyOutlined />}
      disabled={!value.trim()}
      onClick={() =>
        navigator.clipboard
          ?.writeText(value.trim())
          .then(() => message.success(`${label} copied`))
          .catch(() => message.error(`Could not copy ${label}`))
      }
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
  onSave: (payload: Record<string, unknown>) => void;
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
  "https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/22a1aac7-wangp/colab/WanGP_Colab.ipynb";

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
  const [llmKey, setLlmKey] = useState("");
  const [accessKey, setAccessKey] = useState(apiKey);
  const [draftInstance, setDraftInstance] = useState(instanceId);

  useEffect(() => { setAccessKey(apiKey); }, [apiKey]);
  useEffect(() => { setDraftInstance(instanceId); }, [instanceId]);

  useEffect(() => {
    if (!credStatus) return;
    if (credStatus.mode) setMode(credStatus.mode);
    if (credStatus.colab_url) setColabUrl(credStatus.colab_url);
    if (credStatus.llm_base_url) setLlmBaseUrl(credStatus.llm_base_url);
    if (credStatus.llm_model) setLlmModel(credStatus.llm_model);
  }, [credStatus]);

  const handleSave = () => {
    const payload: Record<string, unknown> = {
      mode,
      colab_url: colabUrl.trim(),
      llm_base_url: llmBaseUrl.trim(),
      llm_model: llmModel.trim(),
    };
    if (colabToken.trim()) payload.colab_token = colabToken.trim();
    if (llmKey.trim()) payload.llm_api_key = llmKey.trim();
    onSave?.(payload);
  };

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
              ]}
            />
          </Form.Item>
          <Form.Item label="Colab bridge URL">
            <Input
              value={colabUrl}
              onChange={(e) => setColabUrl(e.target.value)}
              placeholder="https://your-session.trycloudflare.com"
              addonAfter={<CopyUrlButton value={colabUrl} label="bridge URL" />}
            />
          </Form.Item>
          <Form.Item label="Colab bridge token">
            <Input.Password
              value={colabToken}
              onChange={(e) => setColabToken(e.target.value)}
              placeholder={credStatus?.colab_token_set ? "•••• saved — leave blank to keep" : "Paste token from notebook"}
            />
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
          <Form.Item label="Oris API key (leave blank for Ollama)">
            <Input.Password
              value={llmKey}
              onChange={(e) => setLlmKey(e.target.value)}
              placeholder={credStatus?.llm_key_set ? "•••• saved — leave blank to keep" : "optional"}
            />
          </Form.Item>

          <Space wrap>
            <Button type="primary" icon={<SendOutlined />} loading={saving} onClick={handleSave}>
              Save
            </Button>
            <Button icon={<ApiOutlined />} loading={testing} onClick={onTestBridge}>
              Test Colab bridge
            </Button>
            {onTestLlm && (
              <Button icon={<ApiOutlined />} loading={llmTesting} onClick={onTestLlm}>
                Test LLM
              </Button>
            )}
            {onSendTestJob && (
              <Button onClick={onSendTestJob}>Send test job</Button>
            )}
            <Button onClick={applyOllamaPreset}>Use Ollama preset (no key)</Button>
          </Space>
        </Form>

        {llmResult && (
          <Alert
            style={{ marginTop: 14 }}
            type={llmResult.ok ? "success" : "error"}
            showIcon
            message={llmResult.ok ? "Oris LLM answered" : "Oris LLM check failed"}
            description={llmResult.detail || ""}
          />
        )}

        {testResult && (
          <Alert
            style={{ marginTop: 14 }}
            type={testResult.ok ? "success" : "error"}
            showIcon
            message={testResult.ok ? "Colab bridge reachable" : "Bridge test failed"}
            description={testResult.detail || JSON.stringify(testResult)}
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
    </div>
  );
}
