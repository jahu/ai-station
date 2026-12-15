import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { HashRouter } from "react-router-dom";
import App from "./App";
import AccountGate from "./pages/AccountGate";
import "./styles.css";
import "./localune.css";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, staleTime: 3000 } },
});
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <HashRouter>
        <AccountGate>
          <App />
        </AccountGate>
      </HashRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
