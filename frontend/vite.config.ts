import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// In dev, /api calls are proxied to the FastAPI server, so no CORS setup is needed.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" }, // 127.0.0.1, not localhost: Node may resolve localhost to IPv6 (::1), where the backend does not listen
  },
});
