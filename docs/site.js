document.documentElement.classList.add("js");

// Jumps glide after a pointer and are instant from the keyboard.
addEventListener("keydown", () => document.documentElement.classList.add("by-keyboard"), true);
addEventListener("pointerdown", () => document.documentElement.classList.remove("by-keyboard"), true);

// Preview tabs: arrow keys, Home and End move between tools.
const tabs = [...document.querySelectorAll('[role="tab"]')];

// The marker slides after a pointer. From the keyboard it is already there.
const tablist = document.querySelector('[role="tablist"]');

function selectTab(next, slide = false) {
  tablist.toggleAttribute("data-slide", slide);
  tablist.dataset.at = tabs.indexOf(next);
  for (const tab of tabs) {
    const on = tab === next;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).toggleAttribute("data-off", !on);
  }
}

tabs.forEach((tab, index) => {
  tab.addEventListener("click", (event) => selectTab(tab, event.detail > 0));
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
    button.classList.toggle("is-copied", result === "Copied");
    announce(result === "Copied" ? "Copied to clipboard" : "Copying is blocked. The text is selected, so copy it with your keyboard.");
    clearTimeout(timer);
    timer = setTimeout(() => {
      label.textContent = "Copy";
      button.classList.remove("is-copied");
    }, 2000);
  });
}

// Day and night. The label names what the button does; the head script already set the theme.
const toggle = document.getElementById("theme");

function showTheme(theme) {
  const next = theme === "dark" ? "Day" : "Night";
  document.documentElement.dataset.theme = theme;
  toggle.querySelector("[data-label]").textContent = next;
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
  const pet = critter.querySelector(".pet");
  animal.hidden = false;
  animal.addEventListener("click", () => {
    clearTimeout(talk);
    pet.style.setProperty("--pose", getComputedStyle(pet).transform); // The next hop starts here.
    for (const other of critters) other.classList.remove("is-talking");
    void critter.offsetWidth; // Restart the hop on a repeated click.
    critter.classList.add("is-talking");
    announce(critter.querySelector(".bubble").textContent);
    talk = setTimeout(() => critter.classList.remove("is-talking"), 2000);
  });
}

// Everything that waits for the reader plays once, the first time it is on screen.
function onceSeen(target, play, margin = "0%") {
  new IntersectionObserver((entries, observer) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    play();
    observer.disconnect();
  }, { rootMargin: `0% 0% ${margin}` }).observe(target);
}

for (const group of document.querySelectorAll("[data-reveal]")) {
  if (group.getBoundingClientRect().top < innerHeight) continue; // Already read: leave it alone.
  group.classList.add("is-waiting");
  onceSeen(group, () => group.classList.replace("is-waiting", "is-seen"), "-10%");
}

const plumb = document.querySelector(".plumb");
onceSeen(plumb.querySelector(".bob"), () => plumb.classList.add("is-seen"));
