export function scrollExpandedSettings(element: HTMLElement) {
    const section = element.closest<HTMLDetailsElement>("details[open]");
    const modal = section?.closest<HTMLElement>(".routers-modal");
    const heading = section?.querySelector("summary");
    if (!modal || !heading) return;

    modal.scrollTo({
        top: modal.scrollTop + heading.getBoundingClientRect().top - modal.getBoundingClientRect().top - 12,
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    });
}
