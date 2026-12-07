import React, { useId } from "react";

interface BrandLogoProps {
  size?: number;
  className?: string;
}

/**
 * Email envelope emblem styled in the BridgeLabz Solutions palette:
 * Royal Cobalt envelope frame with an Orange -> Amber Gold -> Green flap.
 */
export const BrandLogo: React.FC<BrandLogoProps> = ({ size = 22, className }) => {
  const uid = useId().replace(/:/g, "");
  const frameGradId = `bl-mail-frame-${uid}`;
  const flapGradId = `bl-mail-flap-${uid}`;

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={frameGradId} x1="3" y1="6" x2="29" y2="26" gradientUnits="userSpaceOnUse">
          <stop offset="0%" style={{ stopColor: "var(--logo-frame-start, #0044eb)" }} />
          <stop offset="100%" style={{ stopColor: "var(--logo-frame-end, #2563eb)" }} />
        </linearGradient>
        <linearGradient id={flapGradId} x1="5" y1="10" x2="27" y2="18" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#E86C25" />
          <stop offset="50%" stopColor="#EAA22B" />
          <stop offset="100%" stopColor="#5D9B37" />
        </linearGradient>
      </defs>

      <rect
        x="3.5"
        y="6.5"
        width="25"
        height="19"
        rx="4.8"
        fill="var(--logo-fill, rgba(0, 68, 235, 0.08))"
        stroke={`url(#${frameGradId})`}
        strokeWidth="2.3"
      />

      <path
        d="M5.6 10.2L14.55 16.95C15.41 17.59 16.59 17.59 17.45 16.95L26.4 10.2"
        stroke={`url(#${flapGradId})`}
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
};
