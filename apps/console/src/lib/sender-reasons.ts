/** Why a sender is not verified (`guards.sender`), for a person. */
const REASONS: Readonly<Record<string, string>> = {
  from_ambiguous: "The mail does not name exactly one sender.",
  auth_results_unparseable: "The result of our mail server's sender check cannot be read.",
  no_trusted_auth_results: "Our mail server did not check this mail.",
  auth_not_aligned: "The mail failed our mail server's sender check. A new contact cannot help.",
  contact_not_found: "The address is not a contact in the ERP.",
  contact_lookup_unavailable: "The ERP did not answer. Try again later.",
  contact_mismatch: "The contact in the ERP has another address.",
  contact_unverified: "The contact in the ERP is not marked as verified.",
  lookalike_domain: "The domain looks like a known one but is not the same.",
  cross_buyer: "The sender is a contact of another buyer than this ticket's.",
};

export function senderReason(code: string): string | undefined {
  return Object.hasOwn(REASONS, code) ? REASONS[code] : undefined;
}
