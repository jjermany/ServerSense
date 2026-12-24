import type { ReactNode } from "react";

/** One setting as a single line: what it is on the left, its value or control on the right. */
export default function SettingLine({
  icon,
  name,
  detail,
  htmlFor,
  children,
}: {
  icon?: ReactNode;
  name: string;
  detail: ReactNode;
  /** The control this line names. Its description id is `${htmlFor}-detail`. */
  htmlFor?: string;
  children: ReactNode;
}) {
  return (
    <li className="setting-line">
      {icon && <span className="settings-row-icon" aria-hidden="true">{icon}</span>}
      <div className="setting-line-text">
        {htmlFor ? <label htmlFor={htmlFor}>{name}</label> : <b>{name}</b>}
        <small id={htmlFor && `${htmlFor}-detail`}>{detail}</small>
      </div>
      <div className="setting-line-control">{children}</div>
    </li>
  );
}
