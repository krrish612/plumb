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

// One live region for every message, so an old timer never clears a newer one.
const voice = document.getElementById("copy-status");
let quiet;
function announce(text) {
  clearTimeout(quiet);
  voice.textContent = text;
  quiet = setTimeout(() => { voice.textContent = ""; }, 2000);
}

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
    announce(result === "Copied" ? "Copied to clipboard" : "Copying is blocked. The text is selected, so copy it with your keyboard.");
    clearTimeout(timer);
    timer = setTimeout(() => {
      label.textContent = "Copy";
    }, 2000);
  });
}

// Day and night. The label names what the button does; the head script already set the theme.
const toggle = document.getElementById("theme");

function showTheme(theme) {
  const next = theme === "dark" ? "Day" : "Night";
  document.documentElement.dataset.theme = theme;
  toggle.querySelector("[data-label]").textContent = next;
  toggle.querySelector("use").setAttribute("href", next === "Day" ? "#i-sun" : "#i-moon");
  toggle.setAttribute("aria-label", `${next} mode`);
}
showTheme(document.documentElement.dataset.theme);
toggle.hidden = false;
toggle.addEventListener("click", () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  showTheme(theme);
  try {
    localStorage.setItem("plumb-theme", theme);
  } catch {
    // Storage is blocked: the theme lasts until the page closes.
  }
});

// Pixel animals hop and speak, one at a time.
const critters = [...document.querySelectorAll(".critter")];
let talk;
for (const critter of critters) {
  const animal = critter.querySelector(".animal");
  animal.hidden = false;
  animal.addEventListener("click", () => {
    clearTimeout(talk);
    for (const other of critters) other.classList.remove("is-talking");
    void critter.offsetWidth; // Restart the hop on a repeated click.
    critter.classList.add("is-talking");
    announce(critter.querySelector(".bubble").textContent);
    talk = setTimeout(() => critter.classList.remove("is-talking"), 2000);
  });
}

// The plumb line swings once, the first time its bob is on screen.
const plumb = document.querySelector(".plumb");
new IntersectionObserver((entries, observer) => {
  if (!entries.some((entry) => entry.isIntersecting)) return;
  plumb.classList.add("is-seen");
  observer.disconnect();
}).observe(plumb.querySelector(".bob"));
