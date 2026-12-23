"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { type FormEvent, useRef, useState } from "react";

import { api, ApiError } from "@/api/client";
import { mayPass } from "@/api/query-client";
import { SESSION_PATH, takePage } from "@/api/session";
import type { LoginBody, SignedInUser } from "@/api/types";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/**
 * Sends the personal access token once and forgets it. The token lives only in the input element
 * (no React state, no query or mutation cache). The input has no name and the page's policy
 * forbids native form submissions, so it cannot end up in a URL before the scripts have loaded.
 */
export function SignInForm() {
  const client = useQueryClient();
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function signIn(event: FormEvent): Promise<void> {
    event.preventDefault();
    const field = input.current;
    if (field === null || sending) return;
    const body: LoginBody = { access_token: field.value.trim() };
    field.value = "";
    if (body.access_token === "") {
      setMessage("Enter your access token.");
      return;
    }
    setSending(true);
    setMessage(null);
    try {
      const user = await api<SignedInUser>("POST", "/v1/auth/login", { body });
      client.clear();
      client.setQueryData([SESSION_PATH], user);
      router.replace(takePage());
    } catch (error) {
      setMessage(
        error instanceof ApiError && !mayPass(error)
          ? "Sign-in failed. Check your access token."
          : "The service is not available. Try again later.",
      );
      setSending(false);
      field.focus();
    }
  }

  return (
    <form method="post" onSubmit={(event) => void signIn(event)} className="grid gap-4">
      {message && (
        <Alert variant="destructive">
          <AlertDescription>{message}</AlertDescription>
        </Alert>
      )}
      <div className="grid gap-2">
        <Label htmlFor="access-token">Personal access token</Label>
        <Input
          ref={input}
          id="access-token"
          type="password"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
        />
      </div>
      <Button type="submit" disabled={sending}>
        {sending ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
