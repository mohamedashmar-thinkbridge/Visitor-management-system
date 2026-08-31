import type { Metadata, Viewport } from "next";
import { Mulish } from "next/font/google";

import "./globals.css";
import { DevtoolsGuard } from "@/components/devtools-guard";
import { Providers } from "./providers";

const mulish = Mulish({ variable: "--font-mulish", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Visitor Desk",
  description: "Dynamic visitor and form management platform",
};

// Reception runs this on a tablet. `maximumScale` is left alone deliberately --
// blocking pinch-zoom is an accessibility failure, not a polish detail.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#6d28d9",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${mulish.variable} h-full`}>
      <body className="min-h-full">
        {/* Outside Providers, so the lock screen does not depend on anything the app
            sets up -- and at the root, so the staff desk is covered as well as the
            portal. Whoever is on DEVTOOLS_ALLOW_IPS keeps their console everywhere. */}
        <DevtoolsGuard>
          <Providers>{children}</Providers>
        </DevtoolsGuard>
      </body>
    </html>
  );
}
