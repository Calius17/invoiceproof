import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function IconBase({ size = 16, children, ...props }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  );
}

export function IconCheckCircle(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M6.8 10.2l2.1 2.1 4.4-4.6" />
    </IconBase>
  );
}

export function IconAlertTriangle(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M8.86 3.23a1.3 1.3 0 0 1 2.28 0l6.43 11.58A1.3 1.3 0 0 1 16.43 16.7H3.57a1.3 1.3 0 0 1-1.14-1.89L8.86 3.23z" />
      <path d="M10 7.5v3.5" />
      <circle cx="10" cy="13.75" r="0.6" fill="currentColor" stroke="none" />
    </IconBase>
  );
}

export function IconXCircle(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M7.5 7.5l5 5M12.5 7.5l-5 5" />
    </IconBase>
  );
}

export function IconClock(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 6v4l2.5 1.8" />
    </IconBase>
  );
}

export function IconInfoCircle(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 9v4.5" />
      <circle cx="10" cy="6.5" r="0.6" fill="currentColor" stroke="none" />
    </IconBase>
  );
}

export function IconClipboardCheck(props: IconProps) {
  return (
    <IconBase {...props}>
      <rect x="4" y="3.5" width="12" height="14" rx="1.8" />
      <path d="M7.5 3.5V2.8a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v.7" />
      <path d="M7.3 10.5l1.8 1.8 3.6-3.8" />
    </IconBase>
  );
}

export function IconUpload(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M10 13V4.5" />
      <path d="M6.5 8L10 4.5 13.5 8" />
      <path d="M3.5 13.5v1.8a1.2 1.2 0 0 0 1.2 1.2h10.6a1.2 1.2 0 0 0 1.2-1.2v-1.8" />
    </IconBase>
  );
}

export function IconFiles(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M6 3.5h5.5L15 7v9.5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-12a1 1 0 0 1 1-1z" />
      <path d="M11.5 3.5V7H15" />
      <path d="M7.8 10.5h4.4M7.8 13.2h3" />
    </IconBase>
  );
}

export function IconSearch(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="9" cy="9" r="5.5" />
      <path d="M13.2 13.2L16.8 16.8" />
    </IconBase>
  );
}

export function IconKey(props: IconProps) {
  return (
    <IconBase {...props}>
      <circle cx="6.8" cy="10" r="3.3" />
      <path d="M10.1 10h6.9M14.5 10v2.5M17 10v2" />
    </IconBase>
  );
}

export function IconArrowLeft(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M15.5 10H4.5" />
      <path d="M8.8 5.8L4.5 10l4.3 4.2" />
    </IconBase>
  );
}

export function IconArrowRight(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M4.5 10h11" />
      <path d="M11.2 5.8L15.5 10l-4.3 4.2" />
    </IconBase>
  );
}

export function IconDownload(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M10 3.5V12" />
      <path d="M6.8 9L10 12.2 13.2 9" />
      <path d="M3.5 14v1.5a1 1 0 0 0 1 1h11a1 1 0 0 0 1-1V14" />
    </IconBase>
  );
}

export function IconRefresh(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M15.8 7.5A6.2 6.2 0 0 0 4.6 6.2" />
      <path d="M4.2 3.8v2.8h2.8" />
      <path d="M4.2 12.5a6.2 6.2 0 0 0 11.2 1.3" />
      <path d="M15.8 16.2v-2.8H13" />
    </IconBase>
  );
}

export function IconSliders(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M3.5 6h13M3.5 10h13M3.5 14h13" />
      <circle cx="7" cy="6" r="1.4" fill="currentColor" />
      <circle cx="13" cy="10" r="1.4" fill="currentColor" />
      <circle cx="8.5" cy="14" r="1.4" fill="currentColor" />
    </IconBase>
  );
}

export function IconMenu(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M3.5 5.5h13M3.5 10h13M3.5 14.5h13" />
    </IconBase>
  );
}

export function IconX(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M5.5 5.5l9 9M14.5 5.5l-9 9" />
    </IconBase>
  );
}

export function IconPlus(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M10 4.5v11M4.5 10h11" />
    </IconBase>
  );
}

export function IconShieldCheck(props: IconProps) {
  return (
    <IconBase {...props}>
      <path d="M10 2.6l6 2.3v4.6c0 3.7-2.5 6.7-6 7.9-3.5-1.2-6-4.2-6-7.9V4.9l6-2.3z" />
      <path d="M7.3 10.1l1.9 1.9 3.7-3.8" />
    </IconBase>
  );
}
