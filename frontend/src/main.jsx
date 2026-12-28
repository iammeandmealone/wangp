import React from "react";
import { createRoot } from "react-dom/client";
import { App as AntApp, ConfigProvider, theme } from "antd";
import "antd/dist/reset.css";
import App from "./App.jsx";
import "./index.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <ConfigProvider
      theme={{
        algorithm: theme.darkAlgorithm,
        token: {
          colorPrimary: "#6366f1",
          colorLink: "#818cf8",
          colorBgLayout: "#0b0e13",
          colorBgContainer: "#12161f",
          colorBgElevated: "#171d29",
          colorBorder: "#232c3f",
          colorBorderSecondary: "#1b2333",
          colorText: "#e8ebf3",
          colorTextSecondary: "#9aa3b8",
          colorTextTertiary: "#667085",
          borderRadius: 12,
          borderRadiusLG: 18,
          borderRadiusSM: 10,
          controlHeight: 42,
          fontFamily: 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
        },
        components: {
          Card: { headerFontSize: 16 },
          Segmented: { itemSelectedBg: "#262d42" },
        },
      }}
    >
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>
);
