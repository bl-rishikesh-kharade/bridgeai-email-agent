import React from "react";

interface BridgeLabzMarkProps {
  size?: number;
  className?: string;
}

/**
 * Custom vector mark inspired by the BridgeLabz Solutions 4-arch emblem:
 * Orange accent curve + dot, Cobalt Blue arch, Amber Gold arch, Green rising arch + dot.
 */
export const BridgeLabzMark: React.FC<BridgeLabzMarkProps> = ({ size = 22, className }) => {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 36 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      {/* Orange left dot */}
      <ellipse cx="8.2" cy="11.2" rx="2.0" ry="2.7" fill="#E86C25" />
      {/* Green right dot */}
      <ellipse cx="26.2" cy="5.8" rx="2.6" ry="3.6" fill="#5D9B37" />

      {/* Orange left shoulder arch */}
      <path
        d="M2 16.5C5.2 16.5 7.4 19.3 7.4 27H4.2C4.2 21.8 3.2 19.6 2 19.6V16.5Z"
        fill="#E86C25"
      />
      {/* Cobalt blue lower bridge arch */}
      <path
        d="M7.1 27C7.6 21.4 10.6 18.4 13.7 18.4C16.8 18.4 18.8 21.4 19.1 27H16.0C15.6 23.4 14.7 21.6 13.4 21.6C12.0 21.6 10.7 23.5 10.2 27H7.1Z"
        fill="#0044EB"
      />
      {/* Amber gold main bridge arch */}
      <path
        d="M17.2 27C17.8 18.3 20.9 13.7 24.4 13.7C27.8 13.7 30.2 18.3 30.6 27H27.3C26.9 20.6 25.8 17.2 24.1 17.2C22.3 17.2 20.9 20.7 20.4 27H17.2Z"
        fill="#EAA22B"
      />
      {/* Green ascending right arch */}
      <path
        d="M27.3 27C27.9 17.5 30.8 12.1 34.4 12.1V15.5C32.3 15.5 30.8 19.4 30.5 27H27.3Z"
        fill="#5D9B37"
      />
    </svg>
  );
};
