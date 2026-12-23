import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto max-w-xl p-6">
      <h1 className="mb-2 text-2xl font-semibold">This page does not exist</h1>
      <Link href="/" className="underline underline-offset-4">
        To the start page
      </Link>
    </main>
  );
}
