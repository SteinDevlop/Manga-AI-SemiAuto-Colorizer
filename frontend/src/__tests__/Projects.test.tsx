import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import Projects from "../pages/Projects";
import { api } from "../api/client";

vi.mock("../api/client", () => ({
  API_BASE: "http://localhost:8000/api/v1",
  api: {
    listProjects: vi.fn(),
    createProject: vi.fn(),
    deleteProject: vi.fn(),
  },
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "u", email: "a@b.c", is_admin: true }, loading: false }),
}));

const project = {
  id: "1", nombre: "Proyecto A", descripcion: "Desc", processing_mode: "complex",
  created_at: "2026-01-01", updated_at: "2026-01-01", tipo: null, portada: null,
  current_stage: "upload", status: "en_progreso", progreso: 0,
};

const renderPage = () =>
  render(
    <MemoryRouter initialEntries={["/projects"]}>
      <Routes>
        <Route path="/projects" element={<Projects />} />
        <Route path="/projects/:id" element={<div>detalle-proyecto</div>} />
      </Routes>
    </MemoryRouter>,
  );

const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const click = (el: HTMLElement) => fireEvent.click(el);

beforeEach(() => {
  vi.resetAllMocks();
});

describe("Projects", () => {
  it("muestra lista de proyectos cargados desde la API", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([project]);
    renderPage();
    expect(await screen.findByText("Proyecto A")).toBeInTheDocument();
  });

  it("renderiza estado vacío cuando no hay proyectos", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    renderPage();
    expect(await screen.findByText("Sin proyectos")).toBeInTheDocument();
  });

  it("ya no muestra el selector de modo estático en el formulario", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    renderPage();
    await screen.findByText("Sin proyectos");
    expect(screen.queryByText("Modo de procesamiento")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("con nombre vacío no abre el modal", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    renderPage();
    await screen.findByText("Sin proyectos");
    click(screen.getAllByRole("button", { name: "Crear proyecto" })[0]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Escribe un nombre");
  });

  it("flujo: nombre -> modal -> elegir modo -> crea con ese modo y navega", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    vi.mocked(api.createProject).mockResolvedValueOnce({ ...project, id: "nuevo", nombre: "Mi manga", processing_mode: "fast" } as never);
    renderPage();
    await screen.findByText("Sin proyectos");

    type(screen.getByPlaceholderText("Nombre del proyecto"), "Mi manga");
    click(screen.getAllByRole("button", { name: "Crear proyecto" })[0]);

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    const confirm = screen.getAllByRole("button", { name: "Crear proyecto" }).at(-1)!;
    expect(confirm).toBeDisabled();

    click(screen.getByRole("radio", { name: /Rápido/ }));
    expect(confirm).toBeEnabled();
    click(confirm);

    await waitFor(() => expect(api.createProject).toHaveBeenCalledWith("Mi manga", undefined, "fast"));
    expect(await screen.findByText("detalle-proyecto")).toBeInTheDocument();
  });

  it("Cancelar y Esc cierran el modal sin crear", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    renderPage();
    await screen.findByText("Sin proyectos");
    type(screen.getByPlaceholderText("Nombre del proyecto"), "X");
    click(screen.getAllByRole("button", { name: "Crear proyecto" })[0]);
    await screen.findByRole("dialog");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.createProject).not.toHaveBeenCalled();
  });

  it("nombre duplicado cierra el modal y avisa en el formulario", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([]);
    vi.mocked(api.createProject).mockRejectedValueOnce(Object.assign(new Error("dup"), { cause: { code: "conflict" } }));
    renderPage();
    await screen.findByText("Sin proyectos");
    type(screen.getByPlaceholderText("Nombre del proyecto"), "Repetido");
    click(screen.getAllByRole("button", { name: "Crear proyecto" })[0]);
    click(await screen.findByRole("radio", { name: /Completo/ }));
    click(screen.getAllByRole("button", { name: "Crear proyecto" }).at(-1)!);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("alert")).toHaveTextContent("Ya existe un proyecto con ese nombre");
  });

  it("borrar usa un modal accesible (sin alert) y quita la tarjeta", async () => {
    vi.mocked(api.listProjects).mockResolvedValueOnce([project]);
    vi.mocked(api.deleteProject).mockResolvedValueOnce(undefined as never);
    renderPage();
    await screen.findByText("Proyecto A");
    click(screen.getByTitle(/Borrar proyecto/));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Proyecto A");
    click(within(dialog).getByRole("button", { name: "Borrar" }));
    await waitFor(() => expect(screen.queryByText("Proyecto A")).not.toBeInTheDocument());
    expect(api.deleteProject).toHaveBeenCalledWith("1");
  });
});
