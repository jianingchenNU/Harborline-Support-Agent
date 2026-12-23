import { vi } from "vitest";

import { TICKET } from "./fixtures";

/** What the mocked next/navigation answers; a test file mocks the module with `navigation`. */
export const route = {
  push: vi.fn(),
  replace: vi.fn(),
  pathname: `/tickets/${TICKET}`,
  search: "",
  ticketId: TICKET as string,
};

export const navigation = () => ({
  useRouter: () => route,
  usePathname: () => route.pathname,
  useParams: () => ({ ticketId: route.ticketId }),
  useSearchParams: () => new URLSearchParams(route.search),
});
