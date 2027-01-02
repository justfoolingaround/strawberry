import { expect, it, vi } from "vitest";
import { showDialog } from "./surfaces";

it("restores lost focus without moving it away from a new target", () => {
  class Control {
    focus = vi.fn();
  }
  vi.stubGlobal("HTMLElement", Control);

  try {
    const opener = new Control();
    const body = new Control();
    const page = { activeElement: opener, body };
    const dialog = { showModal: vi.fn(), close: vi.fn() };
    const close = showDialog(dialog, page);
    page.activeElement = body;
    close();
    expect(opener.focus).toHaveBeenCalledOnce();
    page.activeElement = opener;
    const again = showDialog(dialog, page);
    page.activeElement = new Control();
    again();
    expect(opener.focus).toHaveBeenCalledOnce();
    const missing: { activeElement: Control | null; body: Control } = { activeElement: null, body };
    const withoutOpener = showDialog({ showModal: vi.fn(), close: vi.fn() }, missing);
    missing.activeElement = body;
    expect(withoutOpener).not.toThrow();
    expect(dialog.showModal).toHaveBeenCalledTimes(2);
    expect(dialog.close).toHaveBeenCalledTimes(2);
  } finally {
    vi.unstubAllGlobals();
  }
});
