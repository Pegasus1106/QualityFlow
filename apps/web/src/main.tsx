import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, NavLink, Route, Routes } from "react-router-dom";
import { ApiError, Session, loadSession, saveSession } from "./api";
import { Badge } from "./components/ui";
import Login from "./pages/Login";
import Overview from "./pages/Overview";
import Datasets from "./pages/Datasets";
import Live from "./pages/Live";
import Predictions from "./pages/Predictions";
import Models from "./pages/Models";
import Releases from "./pages/Releases";
import Incidents from "./pages/Incidents";
import Audit from "./pages/Audit";
import "./styles.css";

const qc = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  const [session, setSession] = useState<Session | null>(loadSession());
  if (!session) return <Login onLogin={(s) => { saveSession(s); setSession(s); }} />;
  const logout = () => { saveSession(null); qc.clear(); setSession(null); };
  const links: [string, string][] = [
    ["/", "Overview"], ["/datasets", "Datasets"], ["/live", "Live workflow"], ["/predictions", "Predictions"],
    ["/models", "Models"], ["/releases", "Releases"], ["/incidents", "Incidents"], ["/audit", "Audit"],
  ];
  return (
    <div className="shell">
      <header className="top">
        <div className="brand">
          <strong>QualityFlow</strong>
          <Badge kind="warn" title="All machine data, devices, tenants and incidents are simulated.">SIMULATED DATA</Badge>
        </div>
        <p className="tagline">Compare predictive-maintenance models, observe streaming predictions, and control changes with auditable approvals.</p>
        <div className="who">
          {session.user.display_name} · {session.tenant.name} · <Badge kind="info">{session.tenant.role}</Badge>
          <button className="link" onClick={logout}>Sign out</button>
        </div>
      </header>
      <nav aria-label="Main">
        {links.map(([to, label]) => (
          <NavLink key={to} to={to} end={to === "/"}>{label}</NavLink>
        ))}
      </nav>
      <main>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/datasets" element={<Datasets session={session} />} />
          <Route path="/live" element={<Live session={session} />} />
          <Route path="/predictions" element={<Predictions />} />
          <Route path="/models" element={<Models session={session} />} />
          <Route path="/releases" element={<Releases session={session} />} />
          <Route path="/incidents" element={<Incidents session={session} />} />
          <Route path="/incidents/:id" element={<Incidents session={session} />} />
          <Route path="/audit" element={<Audit />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  );
}

const el = document.getElementById("root");
if (el) {
  createRoot(el).render(
    <StrictMode>
      <QueryClientProvider client={qc}>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </QueryClientProvider>
    </StrictMode>,
  );
}
