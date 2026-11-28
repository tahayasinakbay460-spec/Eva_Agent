import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* Next.js ayarları burada */
  // Sunucu (Docker) için: `next build` çalışması gereken her şeyi .next/standalone'a toplar,
  // kutuya node_modules'un tamamı girmez. `npm run dev`'i etkilemez.
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
