import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#060911",
        panel: "rgba(255, 255, 255, 0.035)",
        line: "rgba(255, 255, 255, 0.09)",
        muted: "#94a3b8",
        up: "#34d399",
        down: "#f87171",
        accent: "#38bdf8",
      },
      borderRadius: {
        xl: "0.875rem",
        "2xl": "1.125rem",
      },
    },
  },
  plugins: [],
};

export default config;
