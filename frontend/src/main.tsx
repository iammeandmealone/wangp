import React from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, useLocation } from "react-router";
import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { API_ERROR_EVENT } from "./api";
import { App as AntApp, ConfigProvider, theme } from "antd";
import { ThemeProvider, useStudioTheme } from "./theme";
import "antd/dist/reset.css";
import App from "./App";
import ErrorBoundary from "./components/ErrorBoundary";
import "./index.css";

const queryClient = new QueryClient({
  // Background reads (polling) report failures to the App once, not per poll.
  queryCache: new QueryCache({
    onError: (error) => window.dispatchEvent(new CustomEvent(API_ERROR_EVENT, { detail: error })),
  }),
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});

/** Reset the error boundary whenever the route changes. */
function RoutedErrorBoundary({ children }: { children: React.ReactNode }) {
  const { pathname } = useLocation();
  return <ErrorBoundary locationKey={pathname}>{children}</ErrorBoundary>;
}

const FONT_FAMILY =
  'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';

/** AntD tokens per mode. The palettes mirror the CSS variables in
 * index.css (--bg-layout, --surface, --border, --text-primary, …) so the
 * CSS layer and AntD components always agree. Dark inverts the ink-on-
 * paper identity instead of inventing a new brand color. */
function studioTokens(dark: boolean) {
  return dark
    ? {
        colorPrimary: "#f5f5f5",
        colorLink: "#f5f5f5",
        colorBgLayout: "#0b0b0b",
        colorBgContainer: "#161616",
        colorBgElevated: "#1e1e1e",
        colorBorder: "#2b2b2b",
        colorBorderSecondary: "#222222",
        colorText: "#f5f5f5",
        colorTextSecondary: "#a8a8a8",
        colorTextTertiary: "#737373",
        borderRadius: 10,
        borderRadiusLG: 16,
        borderRadiusSM: 8,
        controlHeight: 40,
        fontFamily: FONT_FAMILY,
      }
    : {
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
        fontFamily: FONT_FAMILY,
      };
}

/** The themed tree: ConfigProvider follows the ThemeProvider mode. */
function ThemedRoot() {
  const { mode } = useStudioTheme();
  const dark = mode === "dark";
  return (
    <ConfigProvider
      theme={{
        algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm,
        token: studioTokens(dark),
        components: {
          Card: { headerFontSize: 15 },
          Segmented: { itemSelectedBg: dark ? "#2b2b2b" : "#e9e9e4" },
          Input: {
            activeShadow: dark
              ? "0 0 0 3px rgba(245, 245, 245, 0.14)"
              : "0 0 0 3px rgba(23, 23, 23, 0.10)",
          },
        },
      }}
    >
      <AntApp>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <RoutedErrorBoundary>
              <App />
            </RoutedErrorBoundary>
          </BrowserRouter>
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ThemeProvider>
      <ThemedRoot />
    </ThemeProvider>
  </React.StrictMode>
);
