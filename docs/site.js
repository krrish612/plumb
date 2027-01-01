document.documentElement.classList.add("js");

// Preview tabs: arrow keys, Home and End move between tools.
const tabs = [...document.querySelectorAll('[role="tab"]')];

function selectTab(next) {
  for (const tab of tabs) {
    const on = tab === next;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).toggleAttribute("data-off", !on);
  }
}

tabs.forEach((tab, index) => {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (event) => {
    const target = {
      ArrowRight: index + 1,
      ArrowDown: index + 1,
      ArrowLeft: index - 1,
      ArrowUp: index - 1,
      Home: 0,
      End: tabs.length - 1,
    }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    const next = tabs[(target + tabs.length) % tabs.length];
    selectTab(next);
    next.focus();
  });
});
selectTab(tabs[0]);

// Copy buttons. If the clipboard is blocked, select the text so it can be copied by hand.
for (const button of document.querySelectorAll("[data-copy]")) {
  const label = button.querySelector("[data-label]");
  const code = document.getElementById(button.dataset.copy);
  let timer;
  button.hidden = false;
  button.addEventListener("click", async () => {
    let result = "Copied";
    try {
      await navigator.clipboard.writeText(code.textContent);
    } catch {
      getSelection().selectAllChildren(code);
      result = "Selected";
    }
    label.textContent = result;
    document.getElementById("copy-status").textContent =
      result === "Copied" ? "Copied to clipboard" : "Copying is blocked. The text is selected, so copy it with your keyboard.";
    clearTimeout(timer);
    timer = setTimeout(() => {
      label.textContent = "Copy";
      document.getElementById("copy-status").textContent = "";
    }, 2000);
  });
}

// The plumb line swings once, the first time its bob is on screen.
const plumb = document.querySelector(".plumb");
new IntersectionObserver((entries, observer) => {
  if (!entries.some((entry) => entry.isIntersecting)) return;
  plumb.classList.add("is-seen");
  observer.disconnect();
}).observe(plumb.querySelector(".bob"));
