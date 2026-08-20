import { useEffect, useState } from "react";
import AdminLoginPage from "./AdminLoginPage";
import AILogPage from "./AILogPage";
import AdminMonitorPage from "./AdminMonitorPage";
import AdminPage from "./AdminPage";
import HomePage from "./HomePage";
import ParticipantAboutPage from "./ParticipantAboutPage";
import ParticipantPage from "./ParticipantPage";
import SimulatePage from "./SimulatePage";
import { LanguageProvider, useLanguage, useT } from "./i18n";
import { navigate } from "./navigation";

function usePathname() {
  const [path, setPath] = useState(window.location.pathname);

  useEffect(() => {
    const handleNavigation = () => setPath(window.location.pathname);
    window.addEventListener("popstate", handleNavigation);
    window.addEventListener("app:navigate", handleNavigation);
    return () => {
      window.removeEventListener("popstate", handleNavigation);
      window.removeEventListener("app:navigate", handleNavigation);
    };
  }, []);

  return path;
}

function LanguageToggle() {
  const { language, setLanguage } = useLanguage();
  return (
    <nav aria-label="Language">
      <button className={language === "en" ? "active" : ""} onClick={() => setLanguage("en")}>EN</button>
      <button className={language === "ja" ? "active" : ""} onClick={() => setLanguage("ja")}>日本語</button>
    </nav>
  );
}

function AppShell() {
  const path = usePathname();
  const t = useT();
  const roomMatch = path.match(/^\/room\/([A-Z0-9]+)$/i);
  const adminRoomMatch = path.match(/^\/admin\/room\/([A-Z0-9]+)$/i);
  let page = <HomePage />;

  if (path === "/admin/login") page = <AdminLoginPage />;
  else if (path === "/admin/ai-log") page = <AILogPage />;
  else if (path === "/admin/simulate") page = <SimulatePage />;
  else if (adminRoomMatch) page = <AdminMonitorPage routeCode={adminRoomMatch[1].toUpperCase()} />;
  else if (path === "/admin") page = <AdminPage />;
  else if (path === "/participant/about") page = <ParticipantAboutPage />;
  else if (path === "/participant") page = <ParticipantPage key="participant-join" />;
  else if (roomMatch) page = <ParticipantPage key={`participant-${roomMatch[1].toUpperCase()}`} routeCode={roomMatch[1].toUpperCase()} />;
  else if (path !== "/") page = <HomePage />;

  return (
    <div className="app-shell">
      <header>
        <button className="brand-button" onClick={() => navigate("/")}>
          <strong>{t("app_title")}</strong>
        </button>
        <LanguageToggle />
      </header>
      <main>{page}</main>
    </div>
  );
}

export default function App() {
  return (
    <LanguageProvider>
      <AppShell />
    </LanguageProvider>
  );
}
