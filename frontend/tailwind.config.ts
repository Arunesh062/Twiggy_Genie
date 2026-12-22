import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        canvas: "#FAF8F5",
        ink: "#1C1917",
        accent: {
          DEFAULT: "#EA580C",
          hover: "#C2410C",
          soft: "#FFF7ED",
        },
      },
    },
  },
  plugins: [],
};

export default config;
