import type { VercelConfig } from "@vercel/config/v1";

const api = new URL(process.env.API_ORIGIN || "");
if (api.protocol !== "https:" || api.origin !== process.env.API_ORIGIN) {
  throw new Error("Set API_ORIGIN to the HTTPS backend origin without a trailing slash");
}

export const config: VercelConfig = {
  framework: null,
  buildCommand: "node build-web.mjs",
  outputDirectory: "dist",
  rewrites: [
    { source: "/login", destination: "/static/login.html" },
    { source: "/api/:path*", destination: api.origin + "/api/:path*" },
    { source: "/health", destination: api.origin + "/health" }
  ],
  headers: [
    {source:"/(.*)", headers:[
      {key:"X-Content-Type-Options", value:"nosniff"},
      {key:"Referrer-Policy", value:"no-referrer"},
      {key:"X-Frame-Options", value:"DENY"}
    ]}
  ]
};
