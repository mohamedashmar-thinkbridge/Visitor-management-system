import type { NextConfig } from "next";

// The API sets its own headers (see backend/app/main.py). These are for the pages,
// which is where a browser actually renders markup and asks for a camera.
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  // The check-in and portal screens photograph visitors. Naming camera here scopes it
  // to this origin and denies everything else the app never asks for -- a visitor
  // kiosk left on a lobby desk should not be able to reach a microphone or a location.
  {
    key: "Permissions-Policy",
    value: "camera=(self), microphone=(), geolocation=(), payment=(), usb=()",
  },
];

// Where the API really lives, when it is not on this origin. Set in a deployment;
// unset locally, where lib/api.ts talks to http://localhost:8000 directly.
//
// The session is a SameSite=Lax cookie (backend/app/auth.py). Lax means the browser
// will not attach it to a cross-site fetch, and two Railway services get two
// hostnames under the public-suffix domain up.railway.app -- which makes them
// cross-site. Login would appear to succeed and every call after it would be 401.
// Proxying /api from the frontend's own origin is what avoids that, and it removes
// CORS from the deployment entirely: the browser only ever talks to one origin.
// Trailing slash stripped rather than documented: the destination below is
// `${apiOrigin}/:path*`, so one stray slash in the deployment's value turns every API
// call into `//auth/login` and a 404 that reads as a routing bug in this file.
const apiOrigin = process.env.API_ORIGIN?.replace(/\/+$/, "");

const nextConfig: NextConfig = {
  // Traced, minimal server bundle for the container image. No effect on `next dev`.
  output: "standalone",
  // A stray lockfile in the home directory makes Next guess the wrong workspace
  // root; pin it to this app.
  turbopack: { root: __dirname },
  headers: async () => [{ source: "/:path*", headers: securityHeaders }],
  ...(apiOrigin && {
    rewrites: async () => [{ source: "/api/:path*", destination: `${apiOrigin}/:path*` }],
  }),
};

export default nextConfig;
