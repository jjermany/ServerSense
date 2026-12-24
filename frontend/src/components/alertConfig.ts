export type AlertConfig = {
  free_percent_threshold: number;
  forecast_days_threshold: number;
  temperature_c_threshold: number;
  notify_storage_low: boolean;
  notify_forecast_low: boolean;
  notify_disk_smart: boolean;
  notify_disk_temperature: boolean;
  notify_container_stopped: boolean;
  notify_sense_jobs: boolean;
  notify_ai_errors: boolean;
  webhook_enabled: boolean;
  webhook_configured: boolean;
  discord_enabled: boolean;
  discord_webhook_url_configured: boolean;
  pushover_enabled: boolean;
  pushover_user_key_configured: boolean;
  pushover_app_token_configured: boolean;
  email_enabled: boolean;
  smtp_host: string;
  smtp_port: number;
  smtp_security: "starttls" | "tls" | "none";
  smtp_username_configured: boolean;
  smtp_password_configured: boolean;
  email_from: string;
  email_to: string;
};

/** Everything the alerts endpoint stores except secrets, which stay saved when left out. */
export const savedAlertValues = (alerts: AlertConfig) => ({
  free_percent_threshold: alerts.free_percent_threshold,
  forecast_days_threshold: alerts.forecast_days_threshold,
  temperature_c_threshold: alerts.temperature_c_threshold,
  notify_storage_low: alerts.notify_storage_low,
  notify_forecast_low: alerts.notify_forecast_low,
  notify_disk_smart: alerts.notify_disk_smart,
  notify_disk_temperature: alerts.notify_disk_temperature,
  notify_container_stopped: alerts.notify_container_stopped,
  notify_sense_jobs: alerts.notify_sense_jobs,
  notify_ai_errors: alerts.notify_ai_errors,
  webhook_enabled: alerts.webhook_enabled,
  discord_enabled: alerts.discord_enabled,
  pushover_enabled: alerts.pushover_enabled,
  email_enabled: alerts.email_enabled,
  smtp_host: alerts.smtp_host,
  smtp_port: alerts.smtp_port,
  smtp_security: alerts.smtp_security,
  email_from: alerts.email_from,
  email_to: alerts.email_to,
});
