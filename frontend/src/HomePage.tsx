import { useT } from "./i18n";
import { navigate } from "./navigation";

export default function HomePage() {
  const t = useT();
  return (
    <section className="landing">
      <div className="landing-copy">
        <p className="eyebrow">{t("home_eyebrow")}</p>
        <h1>{t("home_welcome")}</h1>
      </div>
      <div className="role-grid">
        <button className="role-card" onClick={() => navigate("/admin/login")}>
          <span className="role-icon">A</span>
          <strong>{t("home_admin")}</strong>
          <small>{t("home_admin_hint")}</small>
        </button>
        <button className="role-card" onClick={() => navigate("/participant/about")}>
          <span className="role-icon">P</span>
          <strong>{t("home_participant")}</strong>
          <small>{t("home_participant_hint")}</small>
        </button>
      </div>
    </section>
  );
}
