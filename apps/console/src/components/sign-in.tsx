"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { api } from "@/api/client";
import { SESSION_PATH, takePage } from "@/api/session";
import type { DemoPerson, DemoSignInBody, SignedInUser } from "@/api/types";
import { DemoNotice } from "@/components/demo-notice";
import { SignInForm } from "@/components/sign-in-form";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { usePublicDemo } from "@/hooks/use-public-demo";
import { errorText } from "@/lib/error-text";

/** One click in the public demo, else the access token. The API decides which of the two it is. */
export function SignIn() {
  const demo = usePublicDemo();
  if (demo.isPending) return <p role="status">One moment…</p>;
  if (demo.data === undefined) return <p role="alert">{errorText(demo.error)}</p>;
  if (!demo.data.on) return <SignInForm />;
  return <DemoSignIn people={demo.data.people} />;
}

const SOURCE = "https://github.com/jianingchenNU/Harborline-Support-Agent";

const MAY: Readonly<Record<DemoPerson["role"], string>> = {
  supervisor: "approves claims and releases replies",
  finance: "gives the second key for large amounts",
};

function DemoSignIn({ people }: { people: readonly DemoPerson[] }) {
  const client = useQueryClient();
  const router = useRouter();
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function signIn(person: DemoSignInBody["person"]): Promise<void> {
    setSending(true);
    setProblem(null);
    try {
      const body: DemoSignInBody = { person };
      const user = await api<SignedInUser>("POST", "/v1/auth/demo", { body });
      client.clear();
      client.setQueryData([SESSION_PATH], user);
      router.replace(takePage());
    } catch (error) {
      setProblem(errorText(error));
      setSending(false);
    }
  }

  return (
    <div className="grid gap-4">
      <DemoNotice />
      {problem && (
        <Alert variant="destructive">
          <AlertDescription>{problem}</AlertDescription>
        </Alert>
      )}
      {people.map(({ person, name, role }) => (
        <div key={person} className="grid gap-1">
          <Button disabled={sending} onClick={() => void signIn(person)}>
            Continue as {name} ({role})
          </Button>
          <p className="text-sm text-muted-foreground">
            {name} {MAY[role]}.
          </p>
        </div>
      ))}
      <p className="text-sm">Begin with Sam: the damage claim waits for an approval.</p>
      <p className="text-sm text-muted-foreground">
        <a className="underline" href={SOURCE}>
          Source code
        </a>
        . Product data: Online Retail II by Daqing Chen, CC BY 4.0, changed.
      </p>
    </div>
  );
}
