import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Bell,
  BellRing,
  Bot,
  LoaderCircle,
  Plug,
  ShieldCheck,
  SlidersHorizontal,
  Wrench,
} from "lucide-react";
import { api } from "../api";
import { Card, PageHeader } from "../components/UI";
import SecuritySettings from "../components/SecuritySettings";
import SenseAISettings from "../components/SenseAISettings";
import LibraryFolders, { type LibraryConfig } from "../components/LibraryFolders";
import MediaIntegrations, { type IntegrationsConfig } from "../components/MediaIntegrations";
import StorageScanSettings from "../components/StorageScanSettings";
import AlertSettings from "../components/AlertSettings";
import GeneralSettings, { type GeneralConfig } from "../components/GeneralSettings";
import MaintenanceSettings from "../components/MaintenanceSettings";
import NotificationSettings from "../components/NotificationSettings";
import type { AlertConfig } from "../components/alertConfig";
import type { AIConfig, ShareUsageConfig } from "../types";

const settingsSections = [
  { id: "monitoring", label: "General", description: "Server & display", icon: <SlidersHorizontal /> },
  { id: "security", label: "Security", description: "Account & MFA", icon: <ShieldCheck /> },
  { id: "ai", label: "SENSE AI", description: "Models & features", icon: <Bot /> },
  { id: "alerts", label: "Alerts", description: "Rules & thresholds", icon: <Bell /> },
  { id: "notifications", label: "Notifications", description: "Delivery providers", icon: <BellRing /> },
  { id: "integrations", label: "Integrations", description: "Media & storage scans", icon: <Plug /> },
  { id: "advanced", label: "Maintenance", description: "Backups & diagnostics", icon: <Wrench /> },
];
const sectionFromHash = () => {
  const hash = window.location.hash.slice(1);
  const id = hash.startsWith("ai-") ? "ai" : hash;
  return settingsSections.some((section) => section.id === id) ? id : "monitoring";
};

export default function SettingsPage() {
  const [config, setConfig] = useState<AIConfig>();
  const [alerts, setAlerts] = useState<AlertConfig>();
  const [general, setGeneral] = useState<GeneralConfig>();
  const [integrations, setIntegrations] = useState<IntegrationsConfig>();
  const [libraries, setLibraries] = useState<LibraryConfig>();
  const [shareUsage, setShareUsage] = useState<ShareUsageConfig>();
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [loadError, setLoadError] = useState("");
  const [activeSection, setActiveSection] = useState(sectionFromHash);

  const [loadAttempt, setLoadAttempt] = useState(0);
  const loadSettings = () => {
    setLoadState("loading");
    setLoadError("");
    setLoadAttempt((current) => current + 1);
  };

  // State changes only after the requests settle; the initial render is already "loading".
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const [ai, alertConfig, generalConfig, integrationsConfig, libraryConfig, shareUsageConfig] = await Promise.all([
          api<AIConfig>("/api/settings/ai"),
          api<AlertConfig>("/api/settings/alerts"),
          api<GeneralConfig>("/api/settings/general"),
          api<IntegrationsConfig>("/api/integrations"),
          api<LibraryConfig>("/api/settings/media-libraries"),
          api<ShareUsageConfig>("/api/settings/share-usage"),
        ]);
        if (cancelled) return;
        setConfig(ai);
        setAlerts(alertConfig);
        setGeneral(generalConfig);
        setIntegrations(integrationsConfig);
        setLibraries(libraryConfig);
        setShareUsage(shareUsageConfig);
        setLoadState("ready");
      } catch (error) {
        if (cancelled) return;
        setLoadError(error instanceof Error ? error.message : "Settings could not be loaded.");
        setLoadState("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadAttempt]);

  useEffect(() => {
    const updateSection = () => setActiveSection(sectionFromHash());
    window.addEventListener("hashchange", updateSection);
    return () => window.removeEventListener("hashchange", updateSection);
  }, []);

  if (loadState !== "ready" || !config || !alerts || !general || !integrations || !libraries || !shareUsage) {
    return (
      <div className="page settings-page">
        <PageHeader eyebrow="CONFIGURATION" title="Settings">
          <p className="page-header-note">Choose a section. Save changes in each section before leaving Settings.</p>
        </PageHeader>
        <Card className={`settings-load-state ${loadState === "error" ? "is-error" : ""}`}>
          {loadState === "loading" ? (
            <>
              <LoaderCircle className="spin" aria-hidden="true" />
              <div role="status" aria-live="polite">
                <h2>Loading settings</h2>
                <p>Retrieving the current ServerSense configuration.</p>
              </div>
            </>
          ) : (
            <>
              <AlertTriangle aria-hidden="true" />
              <div>
                <h2>Settings could not be loaded</h2>
                <p role="alert">{loadError}</p>
                <button type="button" className="secondary" onClick={loadSettings}>
                  Try again
                </button>
              </div>
            </>
          )}
        </Card>
      </div>
    );
  }
  return (
    <div className="page settings-page">
      <PageHeader eyebrow="CONFIGURATION" title="Settings">
        <p className="page-header-note">Choose a section. Save changes in each section before leaving Settings.</p>
      </PageHeader>
      <div className="settings-layout">
        <aside aria-label="Settings sections">
          <small>SETTINGS</small>
          {settingsSections.map((section) => (
            <a
              href={`#${section.id}`}
              aria-label={section.label}
              className={activeSection === section.id ? "active" : undefined}
              aria-current={activeSection === section.id ? "location" : undefined}
              onClick={() => setActiveSection(section.id)}
              key={section.id}
            >
              {section.icon}
              <span><b>{section.label}</b><small>{section.description}</small></span>
            </a>
          ))}
        </aside>
        <div className="settings-stack">
          <div hidden={activeSection !== "security"} role="region" aria-label="Security settings"><SecuritySettings active={activeSection === "security"} /></div>
          <SenseAISettings config={config} onConfigChange={setConfig} hidden={activeSection !== "ai"} />
          <AlertSettings config={alerts} onConfigChange={setAlerts} active={activeSection === "alerts"} />
          <GeneralSettings config={general} onConfigChange={setGeneral} active={activeSection === "monitoring"} />
          <NotificationSettings config={alerts} onConfigChange={setAlerts} active={activeSection === "notifications"} />
          <MediaIntegrations initialConfig={integrations} active={activeSection === "integrations"} />
          <LibraryFolders
            initialConfig={libraries}
            active={activeSection === "integrations"}
            demoMode={Boolean(general.demo_mode)}
          />
          <StorageScanSettings
            initialConfig={shareUsage}
            active={activeSection === "integrations"}
            demoMode={Boolean(general.demo_mode)}
          />
          <MaintenanceSettings active={activeSection === "advanced"} />
        </div>
      </div>
    </div>
  );
}
