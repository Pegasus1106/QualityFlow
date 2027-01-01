import { FormEvent, useState } from "react";
import { Session, api } from "../api";
import { Badge, ErrorBox } from "../components/ui";

export default function Login({ onLogin }: { onLogin: (s: Session) => void }) {
  const [username, setUsername] = useState("engineer");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onLogin(await api<Session>("/sessions", { body: { username, password } }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <h1>QualityFlow</h1>
      <p>
        A learning platform for simulated manufacturing-quality operations. <Badge kind="warn">SIMULATED DATA</Badge>
      </p>
      <form onSubmit={submit} aria-label="Sign in">
        <label>
          Demo user
          <select value={username} onChange={(e) => setUsername(e.target.value)}>
            <option value="viewer">viewer (read only)</option>
            <option value="engineer">engineer (import, train, propose)</option>
            <option value="admin">admin (approve, execute)</option>
            <option value="other_engineer">other_engineer (different tenant)</option>
          </select>
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>
        <button type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        <ErrorBox error={error} />
      </form>
      <p className="muted small">Seeded demo accounts only; there is no public registration.</p>
    </div>
  );
}
