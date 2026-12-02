import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import Modal from "../components/Modal";

describe("Modal", () => {
  it("expone role=dialog con título accesible y bloquea el scroll", () => {
    const { unmount } = render(
      <Modal title="Hola" onClose={() => {}}>
        <button>uno</button>
      </Modal>,
    );
    expect(screen.getByRole("dialog", { name: "Hola" })).toHaveAttribute("aria-modal", "true");
    expect(document.body.style.overflow).toBe("hidden");
    unmount();
    expect(document.body.style.overflow).not.toBe("hidden");
  });

  it("Esc y clic en el fondo cierran; locked lo impide", () => {
    const onClose = vi.fn();
    const { rerender } = render(<Modal title="T" onClose={onClose}><button>x</button></Modal>);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.mouseDown(document.querySelector(".ui-modal-backdrop")!);
    expect(onClose).toHaveBeenCalledTimes(2);

    rerender(<Modal title="T" onClose={onClose} locked><button>x</button></Modal>);
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.mouseDown(document.querySelector(".ui-modal-backdrop")!);
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("atrapa el foco con Tab y devuelve el foco al cerrar", () => {
    const trigger = document.createElement("button");
    document.body.appendChild(trigger);
    trigger.focus();
    const { unmount } = render(
      <Modal title="T" onClose={() => {}}>
        <button>a</button>
        <button>b</button>
      </Modal>,
    );
    const [a, b] = [screen.getByText("a"), screen.getByText("b")];
    expect(document.activeElement).toBe(a);
    b.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(a);
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(b);
    unmount();
    expect(document.activeElement).toBe(trigger);
    trigger.remove();
  });
});
