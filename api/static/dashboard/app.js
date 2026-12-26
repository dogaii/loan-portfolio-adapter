"use strict";

// Only aggregated counts reach this chart. All authentication stays server-side.
(() => {
  const number = new Intl.NumberFormat("en-US");
  document.querySelectorAll("[data-number]").forEach(node => {
    const value = node.textContent.trim();
    if (/^\d+$/.test(value)) node.textContent = number.format(Number(value));
  });

  document.querySelectorAll("[data-row]").forEach(button => {
    button.addEventListener("click", () => {
      document.getElementById(button.dataset.row).showModal();
    });
  });

  const filter = document.querySelector(".issue-switch");
  if (filter) {
    filter.hidden = false;
    filter.querySelectorAll("button").forEach(button => button.addEventListener("click", () => {
      filter.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b === button ? "true" : "false"));
      document.querySelectorAll(".issues").forEach(list => {
        const entries = list.querySelectorAll(".issue");
        if (!entries.length) return;
        entries.forEach(entry => {
          entry.hidden = button.dataset.severity !== "all" && !entry.classList.contains(button.dataset.severity);
        });
        let empty = list.querySelector(".no-results");
        if (!empty) {
          empty = document.createElement("p");
          empty.className = "no-results muted";
          empty.textContent = "No matching issues.";
          empty.setAttribute("role", "status");
          list.append(empty);
        }
        empty.hidden = Boolean(list.querySelector(".issue:not([hidden])"));
      });
    }));
  }

  let busy = false;
  document.querySelectorAll("form[data-busy]").forEach(form => {
    form.addEventListener("submit", event => {
      if (busy) {
        event.preventDefault();
        return;
      }
      busy = true;
      const status = document.getElementById("busy");
      status.textContent = form.dataset.busy;
      status.hidden = false;
      document.querySelectorAll("form[data-busy] button").forEach(b => b.disabled = true);
      form.querySelector("button").textContent = form.dataset.busy;
    });
  });
  // Do not redisplay a cached banking page when navigating back after sign-out.
  window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });

  const ring = document.querySelector(".ring");
  if (ring) ring.style.setProperty("--share", 100 * Number(ring.dataset.current) /
      Number(ring.dataset.total) + "%");

  const plot = document.getElementById("plot");
  if (!plot) return;
  const calendar = JSON.parse(document.getElementById("schedule").textContent);
  const picker = document.getElementById("year");
  const indicator = document.getElementById("point");
  const months = "January February March April May June July August September October November December".split(" ");
  const draw = (parent, name, attrs, text) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg", name);
    Object.entries(attrs).forEach(([key, val]) => element.setAttribute(key, String(val)));
    if (text !== undefined) element.textContent = text;
    parent.append(element);
    return element;
  };
  let moveMarker;
  function render() {
    const {clientWidth: width, clientHeight: height} = plot;
    if (width < 100 || height < 80) return;
    const year = picker.value;
    const data = calendar[year];
    const high = Math.max(...data);
    const peak = data.indexOf(high);
    const factor = 10 ** Math.floor(Math.log10(Math.max(high, 1)));
    const tick = Math.max(1, Math.ceil((high * 1.08) / (factor * 0.4)) * factor / 10);
    const step = Math.ceil(tick);
    const left = 10 + Math.max(12, number.format(4 * step).length * 7);
    const base = height - 23;
    const gap = (width - left - 13) / 11;
    const x = i => left + gap * i;
    const y = i => base - (base - 25) * data[i] / (4 * step);
    plot.replaceChildren();
    const svg = draw(plot, "svg", {viewBox:"0 0 "+width+" "+height,role:"img",
      "aria-label":"Monthly installment counts in "+year+". "+months.map((m,i) => m+" "+number.format(data[i])).join(", ")});
    const gradient = draw(draw(svg,"defs",{}),"linearGradient",{id:"aqua",x1:0,y1:0,x2:0,y2:1});
    draw(gradient,"stop",{offset:"0%","stop-color":"var(--teal)","stop-opacity":0.31});
    draw(gradient,"stop",{offset:"100%","stop-color":"var(--teal)","stop-opacity":0.015});
    for (let j=0; j<=4; j++) {
      const pos = base - (base - 25) * j / 4;
      draw(svg,"line",{x1:left,x2:x(11),y1:pos,y2:pos,stroke:"var(--line)"});
      draw(svg,"text",{x:left-7,y:pos+4,"text-anchor":"end"},number.format(j*step));
    }
    months.forEach((m,i) => {
      if (i % (gap < 19 ? 3 : gap < 32 ? 2 : 1) === 0)
        draw(svg,"text",{x:x(i),y:height-4,"text-anchor":"middle"},m.slice(0,3));
    });
    // A monotone curve keeps the line within adjacent monthly observations.
    const diff = i => y(i+1)-y(i);
    function slope(i) {
      if (i===0) return diff(0);
      if (i===11) return diff(10);
      const a=diff(i-1), b=diff(i);
      return a*b <= 0 ? 0 : 2*a*b/(a+b);
    }
    let path = "M "+x(0)+" "+y(0);
    for (let i=1;i<12;i++) {
      path += " C "+[x(i-1)+gap/3,y(i-1)+slope(i-1)/3,x(i)-gap/3,y(i)-slope(i)/3,x(i),y(i)].join(" ");
    }
    draw(svg,"path",{d:path+" L "+x(11)+" "+base+" L "+left+" "+base+" Z",fill:"url(#aqua)"});
    draw(svg,"path",{d:path,stroke:"var(--teal)","stroke-width":2.5,fill:"none"});
    const marker = draw(svg,"g",{"aria-hidden":"true"});
    const select = i => {
      marker.replaceChildren();
      const label = number.format(data[i]);
      const px=x(i), py=y(i), w=Math.max(40,18+label.length*7.4);
      const cx = Math.min(width-w/2,Math.max(left+w/2,px));
      const top=Math.max(0,py-33);
      draw(marker,"line",{x1:px,y1:py,x2:px,y2:base,stroke:"var(--teal)",opacity:.6,"stroke-dasharray":"3 4"});
      draw(marker,"circle",{cx:px,cy:py,r:9,fill:"var(--teal)",opacity:.15});
      draw(marker,"circle",{cx:px,cy:py,r:5,fill:"var(--teal)",stroke:"var(--card)","stroke-width":2.5});
      draw(marker,"rect",{x:cx-w/2,y:top,width:w,height:22,rx:5,fill:"var(--mint)"});
      draw(marker,"text",{x:cx,y:top+15,class:"tag","text-anchor":"middle"},label);
      indicator.textContent=months[i]+" "+year+" · "+label+(data[i]===1?" installment":" installments");
    };
    select(peak);
    moveMarker=event=>select(event ? Math.max(0,Math.min(11,Math.round(
      (event.clientX-plot.getBoundingClientRect().left-left)/gap))) : peak);
    document.querySelectorAll("[data-year]").forEach(el=>el.hidden=el.dataset.year!==year);
  }
  plot.addEventListener("pointermove", e=>moveMarker?.(e));
  plot.addEventListener("pointerdown", e=>moveMarker?.(e));
  plot.addEventListener("pointerleave", e=>{ if (e.pointerType!=="touch") moveMarker?.(); });
  picker.addEventListener("change",render);
  new ResizeObserver(render).observe(plot);
  render();
})();
