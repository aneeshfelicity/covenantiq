import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";
import { PersonaProvider } from "@/lib/persona";
import { Footer, TopBar } from "@/components/TopBar";

export const metadata: Metadata = {
  title: "CovenantIQ",
  description: "Corporate Credit & Covenant Intelligence Workbench",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <PersonaProvider>
          <TopBar />
          <main className="mx-auto max-w-[1600px] px-4 py-4">{children}</main>
          <Footer />
        </PersonaProvider>
      </body>
    </html>
  );
}
