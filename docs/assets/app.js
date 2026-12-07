(() => {
  // Mobile menu toggle
  const mobileBtn = document.getElementById("mobile-menu-btn");
  const mobileMenu = document.getElementById("mobile-menu");
  if (mobileBtn && mobileMenu) {
    mobileBtn.addEventListener("click", () => {
      const open = mobileMenu.classList.toggle("hidden");
      mobileBtn.setAttribute("aria-expanded", String(!open));
    });
    for (const link of mobileMenu.querySelectorAll("a")) {
      link.addEventListener("click", () => {
        mobileMenu.classList.add("hidden");
        mobileBtn.setAttribute("aria-expanded", "false");
      });
    }
  }

  // Resolve repository & release URLs dynamically when hosted on *.github.io
  const resolveRepoSlug = () => {
    const host = window.location.hostname;
    if (host.endsWith(".github.io")) {
      const owner = host.slice(0, -".github.io".length);
      const segments = window.location.pathname.split("/").filter(Boolean);
      const repo = segments[0] || `${owner}.github.io`;
      return `${owner}/${repo}`;
    }
    return "Saatwik-ss/REGIS";
  };

  const slug = resolveRepoSlug();
  const baseRepo = `https://github.com/${slug}`;
  const releasesBase = `${baseRepo}/releases/latest/download`;

  for (const el of document.querySelectorAll("[data-repo-link]")) {
    const suffix = el.getAttribute("data-repo-link") || "";
    el.setAttribute("href", `${baseRepo}${suffix}`);
  }
  for (const el of document.querySelectorAll("[data-release-asset]")) {
    const asset = el.getAttribute("data-release-asset");
    if (asset) {
      el.setAttribute("href", `${releasesBase}/${asset}`);
    }
  }
  for (const el of document.querySelectorAll("[data-repo-text]")) {
    el.textContent = el.textContent.replaceAll("Saatwik-ss/REGIS", slug);
  }

  // Accessible tablists with find-in-page beforematch support
  const initTablist = (tablist) => {
    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
    const panels = tabs.map((tab) =>
      document.getElementById(tab.dataset.panel || "")
    ).filter(Boolean);

    const selectTab = (selected, moveFocus = false) => {
      tabs.forEach((tab, idx) => {
        const active = tab === selected;
        tab.setAttribute("aria-selected", String(active));
        tab.toggleAttribute("focusgroupstart", active);
        tab.tabIndex = active ? 0 : -1;
        const panel = panels[idx];
        if (panel) {
          if (active) {
            panel.removeAttribute("hidden");
            panel.tabIndex = 0;
          } else {
            panel.setAttribute("hidden", "until-found");
            panel.removeAttribute("tabindex");
          }
        }
      });
      selected.scrollIntoView({ block: "nearest", inline: "nearest", container: "nearest" });
      if (moveFocus) selected.focus();
    };

    tabs.forEach((tab, idx) => {
      tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
      tab.addEventListener("click", () => selectTab(tab));
      tab.addEventListener("keydown", (e) => {
        let next = null;
        if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
        else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
        else if (e.key === "Home") next = tabs[0];
        else if (e.key === "End") next = tabs[tabs.length - 1];
        if (next) {
          e.preventDefault();
          selectTab(next, true);
        }
      });
      const panel = panels[idx];
      if (panel) {
        panel.addEventListener("beforematch", () => selectTab(tab));
      }
    });
  };

  for (const list of document.querySelectorAll('[role="tablist"]')) {
    initTablist(list);
  }

  // Copy buttons
  for (const btn of document.querySelectorAll("[data-copy-target]")) {
    btn.addEventListener("click", async () => {
      const target = document.getElementById(btn.dataset.copyTarget || "");
      if (!target) return;
      const text = target.textContent.trim();
      const labelEl = btn.querySelector("span") || btn;
      const prev = labelEl.textContent;
      try {
        await navigator.clipboard.writeText(text);
        labelEl.textContent = "Copied";
      } catch {
        labelEl.textContent = "Select text";
      }
      setTimeout(() => {
        labelEl.textContent = prev;
      }, 1600);
    });
  }
})();
