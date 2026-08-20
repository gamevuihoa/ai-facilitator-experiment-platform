import { FormEvent, useState } from "react";
import { adminLogin } from "./api";
import { navigate } from "./navigation";

export default function AdminLoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  async function login(event: FormEvent) {
    event.preventDefault();
    try {
      await adminLogin(username, password);
      navigate("/admin");
    } catch (loginError) {
      setError((loginError as Error).message);
    }
  }

  return (
    <section className="card narrow">
      <p className="eyebrow">Admin access</p>
      <h2>Admin login</h2>
      <form onSubmit={login} className="stack">
        <label>Username<input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required /></label>
        <label>Password<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></label>
        <button className="primary">Log in</button>
        <button type="button" onClick={() => navigate("/")}>Back</button>
        {error && <p className="error">{error}</p>}
      </form>
    </section>
  );
}
