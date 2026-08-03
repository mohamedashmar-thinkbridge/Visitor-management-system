import type { Metadata } from "next";
import { Mulish } from "next/font/google";

import "./globals.css";
import { Providers } from "./providers";

const mulish = Mulish({ variable: "--font-mulish", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Visitor Desk",
  description: "Dynamic visitor and form management platform",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${mulish.variable} h-full`}>
      <body className="min-h-full">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
