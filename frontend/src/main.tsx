import React from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, useLocation } from "react-router";
import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { API_ERROR_EVENT } from "./api";
import { App as AntApp, ConfigProvider, theme } from "antd";
import "antd/dist/reset.css";
import App from "./App.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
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
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <RoutedErrorBoundary>
              <App />
            </RoutedErrorBoundary>
          </BrowserRouter>
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>
);
