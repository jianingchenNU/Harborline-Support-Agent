import type { Metadata } from "next";

import { SignInForm } from "@/components/sign-in-form";

export const metadata: Metadata = { title: "Sign in | Harborline Support Agent" };

export default function SignInPage() {
  return (
    <main className="mx-auto flex min-h-screen max-w-sm flex-col justify-center gap-6 p-6">
      <div>
        <p className="text-sm text-muted-foreground">Harborline Support Agent</p>
        <h1 className="text-2xl font-semibold">Sign in to the console</h1>
      </div>
      <SignInForm />
    </main>
  );
}
