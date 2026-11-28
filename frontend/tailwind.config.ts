import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#0c0e12",
        panel: "#14181f",
        line: "#2a3140",
        muted: "#8b97a8",
        up: "#3dd68c",
        down: "#f07178",
      },
    },
  },
  plugins: [],
};

export default config;
