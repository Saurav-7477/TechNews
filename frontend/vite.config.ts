import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    // `npm run dev` talks to `hub api` running on the host.
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
