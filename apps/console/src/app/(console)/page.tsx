"use client";

import Link from "next/link";

import { hasRole, useUser } from "@/api/session";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { AREAS } from "@/lib/navigation";

export default function StartPage() {
  const user = useUser();
  return (
    <>
      <h1 className="mb-6 text-2xl font-semibold">Console</h1>
      <ul className="grid gap-4 sm:grid-cols-2">
        {AREAS.filter(({ roles }) => hasRole(user, roles)).map(({ href, name, about }) => (
          <li key={href}>
            <Card>
              <CardHeader>
                <CardTitle>
                  <Link href={href} className="underline underline-offset-4">
                    {name}
                  </Link>
                </CardTitle>
                <CardDescription>{about}</CardDescription>
              </CardHeader>
            </Card>
          </li>
        ))}
      </ul>
    </>
  );
}
