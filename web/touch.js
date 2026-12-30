// SPDX-License-Identifier: AGPL-3.0-or-later
// A key that is held: `act(down, event)`. Enter and space give a short press. Down and up arrive in order
export function tap(target, act) {
  let held = false,
    last = Promise.resolve();
  const send = (down, e) => {
    last = last.then(() => act(down, e)).catch(() => {});
  };
  target.addEventListener("pointerdown", (e) => {
    target.setPointerCapture(e.pointerId);
    held = true;
    send(true, e);
  });
  for (const end of ["pointerup", "pointercancel"])
    target.addEventListener(end, (e) => {
      if (!held) return;
      held = false;
      last = last.then(() => new Promise((later) => setTimeout(later, 80)));
      send(false, e);
    });
  target.addEventListener("click", (e) => {
    if (e.detail) return; // a pointer's: done above
    send(true, e);
    last = last.then(() => new Promise((later) => setTimeout(later, 80)));
    send(false, e);
  });
}
