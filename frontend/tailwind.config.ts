import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        canvas: "var(--canvas)",
        "canvas-subtle": "var(--canvas-subtle)",
        "canvas-inset": "var(--canvas-inset)",
        border: "var(--border)",
        "border-muted": "var(--border-muted)",
        fg: "var(--fg)",
        "fg-muted": "var(--fg-muted)",
        "fg-subtle": "var(--fg-subtle)",
        accent: "var(--accent)",
        "accent-subtle": "var(--accent-subtle)",
        open: "var(--open)",
        "open-subtle": "var(--open-subtle)",
        merged: "var(--merged)",
        "merged-subtle": "var(--merged-subtle)",
        danger: "var(--danger)",
        "danger-subtle": "var(--danger-subtle)",
        attention: "var(--attention)",
        "attention-subtle": "var(--attention-subtle)",
      },
      fontFamily: {
        sans: [
          "-apple-system",
          "BlinkMacSystemFont",
          "Segoe UI",
          "Noto Sans",
          "Helvetica",
          "Arial",
          "sans-serif",
        ],
        mono: [
          "ui-monospace",
          "SFMono-Regular",
          "SF Mono",
          "Menlo",
          "Consolas",
          "Liberation Mono",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};

export default config;
