import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Market terminal",
  description: "Personal analysis terminal. Not investment advice.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
