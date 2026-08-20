import { Component, type ErrorInfo, type ReactNode } from "react";

interface ErrorBoundaryProps { children: ReactNode; }
interface ErrorBoundaryState { failed: boolean; }

function prefersJapanese() {
  try {
    if (window.localStorage.getItem("app_language") === "ja") return true;
  } catch {
    // Language storage can be blocked in private or managed browser sessions.
  }
  return window.navigator.language.toLowerCase().startsWith("ja");
}

export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { failed: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("The application UI failed to render.", error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    const japanese = prefersJapanese();
    return (
      <main className="recovery-shell">
        <section className="card narrow recovery-card" role="alert">
          <h1>{japanese ? "画面を復旧できませんでした" : "The screen could not be restored"}</h1>
          <p>{japanese
            ? "入力済みのデータは保存されています。ページを再読み込みしてください。"
            : "Your submitted data is still saved. Please reload this page."}</p>
          <button className="primary" onClick={() => window.location.reload()}>
            {japanese ? "再読み込み" : "Reload"}
          </button>
        </section>
      </main>
    );
  }
}
