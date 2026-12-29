import React from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { App as AntApp, ConfigProvider, theme } from "antd";
import "antd/dist/reset.css";
import App from "./App.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import "./index.css";

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider
      theme={{
        algorithm: theme.defaultAlgorithm,
        token: {
          colorPrimary: "#171717",
          colorLink: "#171717",
          colorBgLayout: "#f6f6f4",
          colorBgContainer: "#ffffff",
          colorBgElevated: "#ffffff",
          colorBorder: "#e3e3de",
          colorBorderSecondary: "#ececea",
          colorText: "#171717",
          colorTextSecondary: "#6b6f76",
          colorTextTertiary: "#9a9da3",
          borderRadius: 10,
          borderRadiusLG: 16,
          borderRadiusSM: 8,
          controlHeight: 40,
          fontFamily: 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
        },
        components: {
          Card: { headerFontSize: 15 },
          Segmented: { itemSelectedBg: "#e9e9e4" },
        },
      }}
    >
      <AntApp>
        <BrowserRouter>
          <ErrorBoundary>
            <App />
          </ErrorBoundary>
        </BrowserRouter>
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>
);
