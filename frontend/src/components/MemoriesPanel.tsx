import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Input, Popconfirm, Space, Tag, Typography, message } from "antd";
import { DeleteOutlined, ReloadOutlined } from "@ant-design/icons";

import { api, friendlyError } from "../api";
import type { OrisMemory } from "../types";

const { Text } = Typography;

const KIND_COLORS: Record<string, string> = {
  preference: "geekblue",
  fact: "green",
  note: "default",
};

/**
 * Studio-wide Oris memory (all chats): facts/preferences Oris was taught to
 * remember ("remember that I prefer vertical reels"). Listed newest-first
 * from GET /api/oris/memories; forgetting deletes via DELETE. Refetches when
 * `refreshKey` changes (OrisView passes the message count, so a remember /
 * forget in chat shows up here right away).
 */
export default function MemoriesPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [items, setItems] = useState<OrisMemory[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [deletingId, setDeletingId] = useState<string | null>(null);
  // Overlapping loads (search + refresh + chat-driven reloads) must land in
  // order, and forget must be single-flight even if confirm fires twice.
  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const deletingRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const load = useCallback(async (q = "") => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setError("");
    try {
      const items = await api.memories(q);
      if (mountedRef.current && loadSeqRef.current === seq) setItems(items);
    } catch (err) {
      if (mountedRef.current && loadSeqRef.current === seq) {
        setError(friendlyError(err, "Could not load Oris memory."));
      }
    } finally {
      if (mountedRef.current && loadSeqRef.current === seq) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(query);
    // Reload on mount and whenever the chat grows (remember/forget via chat).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshKey]);

  const handleForget = async (m: OrisMemory) => {
    if (deletingRef.current) return;  // a second confirm would 404 after the first lands
    deletingRef.current = true;
    setDeletingId(m.id);
    try {
      await api.deleteMemory(m.id);
      setItems((prev) => prev.filter((x) => x.id !== m.id));
      message.success("Forgotten");
    } catch (err) {
      message.error(friendlyError(err, "Could not forget that memory."));
    } finally {
      deletingRef.current = false;
      if (mountedRef.current) setDeletingId(null);
    }
  };

  return (
    <div className="wv-memory-panel">
      <Space style={{ marginBottom: 4 }} align="center">
        <Text strong>Oris memory</Text>
        <Button
          size="small"
          type="text"
          icon={<ReloadOutlined />}
          loading={loading}
          onClick={() => void load(query)}
          aria-label="Refresh memories"
        />
      </Space>
      <Text type="secondary" style={{ display: "block", fontSize: 12, marginBottom: 8 }}>
        Kept across all chats. Teach Oris in chat: “remember that I prefer vertical reels”.
      </Text>
      <Input.Search
        size="small"
        allowClear
        placeholder="Search memories…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onSearch={(v) => void load(v)}
        onClear={() => { setQuery(""); void load(""); }}
        style={{ marginBottom: 8 }}
      />
      {error ? (
        <Alert type="warning" showIcon message={error} style={{ marginBottom: 8 }} />
      ) : null}
      {loading && items.length === 0 ? (
        <Text type="secondary">Loading memories…</Text>
      ) : items.length === 0 ? (
        <Empty
          description={query ? "No memories match that search" : "Nothing remembered yet"}
          image={Empty.PRESENTED_IMAGE_SIMPLE}
        />
      ) : (
        <div className="wv-memory-list">
          {items.map((m) => (
            <div key={m.id} className="wv-memory-item">
              <Space size={6} align="start" style={{ width: "100%", justifyContent: "space-between" }}>
                <span style={{ flex: 1 }}>
                  <Tag color={KIND_COLORS[m.kind] || "default"} style={{ marginBottom: 4 }}>{m.kind}</Tag>
                  <div style={{ fontSize: 13 }}>{m.text}</div>
                </span>
                <Popconfirm
                  title="Forget this memory?"
                  okText="Forget"
                  cancelText="Keep"
                  onConfirm={() => void handleForget(m)}
                >
                  <Button
                    size="small"
                    type="text"
                    danger
                    icon={<DeleteOutlined />}
                    loading={deletingId === m.id}
                    aria-label="Forget this memory"
                  />
                </Popconfirm>
              </Space>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
