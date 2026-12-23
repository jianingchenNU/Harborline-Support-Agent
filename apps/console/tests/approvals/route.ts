import { vi } from "vitest";

import { APPROVAL } from "../tickets/fixtures";

/** What the mocked next/navigation answers; a test file mocks the module with `navigation`. */
export const route = { approvalId: APPROVAL as string, replace: vi.fn(), push: vi.fn() };

export const navigation = () => ({
  useRouter: () => route,
  usePathname: () => `/approvals/${route.approvalId}`,
  useParams: () => ({ approvalId: route.approvalId }),
});
