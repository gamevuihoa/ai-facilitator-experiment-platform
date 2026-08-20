import { useT } from "./i18n";
import { navigate } from "./navigation";

const SECTIONS = ["purpose", "roles", "tasks", "time", "data", "rights"] as const;

export default function ParticipantAboutPage() {
  const t = useT();

  return (
    <section className="about-page">
      <div className="about-heading">
        <p className="eyebrow">{t("about_eyebrow")}</p>
        <h1>{t("about_title")}</h1>
      </div>
      <div className="about-details">
        {SECTIONS.map((section, index) => (
          <article className="about-detail" key={section}>
            <span className="about-number">{index + 1}</span>
            <div>
              <h2>{t(`about_${section}_title`)}</h2>
              <p>{t(`about_${section}`)}</p>
            </div>
          </article>
        ))}
      </div>
      <div className="about-actions">
        <button type="button" onClick={() => navigate("/")}>{t("join_back")}</button>
        <button className="primary" type="button" onClick={() => navigate("/participant")}>{t("about_continue")}</button>
      </div>
    </section>
  );
}
