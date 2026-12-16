import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const backendTarget = process.env.VITE_BACKEND_URL || "http://localhost:8000";

function netlabHeadPlugin(): Plugin {
  let apiOrigin: string | null = null;
  return {
    name: "netlab-head-hints",
    configResolved(resolved) {
      const env = loadEnv(resolved.mode, resolved.root, "");
      const raw = (env.VITE_API_BASE_URL || "").trim();
      if (!raw) return;
      try {
        const parsed = new URL(raw);
        if (parsed.protocol === "http:" || parsed.protocol === "https:") {
          apiOrigin = parsed.origin;
        }
      } catch {
        // Ignore invalid build-time URL; runtime validation handles config errors.
      }
    },
    transformIndexHtml: {
      order: "post",
      handler(_html, ctx) {
        const tags: Array<{
          tag: string;
          attrs: Record<string, string | boolean>;
          injectTo: "head";
        }> = [];
        if (apiOrigin) {
          tags.push(
            {
              tag: "link",
              attrs: { rel: "preconnect", href: apiOrigin, crossorigin: "" },
              injectTo: "head",
            },
            {
              tag: "link",
              attrs: { rel: "dns-prefetch", href: apiOrigin },
              injectTo: "head",
            }
          );
        }
        if (ctx.bundle) {
          const preloadTargets = [
            "inter-latin-400-normal-",
            "inter-latin-600-normal-",
          ];
          for (const fileName of Object.keys(ctx.bundle)) {
            if (
              fileName.endsWith(".woff2") &&
              preloadTargets.some((prefix) => fileName.includes(prefix))
            ) {
              tags.push({
                tag: "link",
                attrs: {
                  rel: "preload",
                  as: "font",
                  type: "font/woff2",
                  href: `/${fileName}`,
                  crossorigin: "",
                },
                injectTo: "head",
              });
            }
          }
        }
        return tags;
      },
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), netlabHeadPlugin()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("/@xterm/")) {
            return "vendor-xterm";
          }
          if (id.includes("/@xyflow/") || id.includes("/d3-")) {
            return "vendor-xyflow";
          }
          if (
            id.includes("/node_modules/react/") ||
            id.includes("/node_modules/react-dom/") ||
            id.includes("/node_modules/scheduler/")
          ) {
            return "vendor-react";
          }
          return "vendor";
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: backendTarget,
        changeOrigin: true,
        ws: true,
      },
    },
  },
});
