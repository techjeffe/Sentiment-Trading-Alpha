import "./globals.css";
import GlobalRemoteControlBanner from "@/components/GlobalRemoteControlBanner";
import { AnalysisProvider } from "@/lib/context/AnalysisContext";
import { GlobalNav } from "@/components/GlobalNav";
import Link from "next/link";

export const metadata = {
  title: "Sentiment Trading Alpha",
  description: "Sentiment-driven trading signals for 3x leveraged ETFs",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="bg-gray-900 text-white antialiased">
        <AnalysisProvider>
          <GlobalRemoteControlBanner />
          <GlobalNav />
          {children}
          <footer className="border-t border-slate-800 bg-slate-900 py-6 text-center text-xs text-slate-600">
            Educational use only · Not financial advice · Trading leveraged ETFs carries significant risk
            {" · "}
            <Link href="/about" className="text-slate-500 hover:text-slate-300 underline-offset-2 hover:underline">About</Link>
          </footer>
        </AnalysisProvider>
      </body>
    </html>
  );
}
