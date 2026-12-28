"use strict";

const SEEN = "sebastian-alerts";

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/#brief";
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
    for (const client of windows) {
      if ("focus" in client) {
        client.focus();
        if ("navigate" in client) client.navigate(url);
        return;
      }
    }
    if (self.clients.openWindow) return self.clients.openWindow(url);
  }));
});

self.addEventListener("periodicsync", (event) => {
  if (event.tag === "sebastian-alerts") event.waitUntil(showFreshAlerts());
});

self.addEventListener("message", (event) => {
  if (event.data === "check-alerts") event.waitUntil(showFreshAlerts());
});

async function showFreshAlerts() {
  if (self.Notification && Notification.permission !== "granted") return;
  const response = await fetch("/api/alerts", { cache: "no-store" });
  if (!response.ok) return;
  const payload = await response.json();
  const seen = await readSeen();
  const fresh = (payload.alerts || []).filter((alert) => !seen.includes(alert.id));
  for (const alert of fresh) {
    await self.registration.showNotification(alert.title, {
      body: alert.body,
      tag: alert.id,
      icon: "/icon.svg",
      data: { url: alert.url },
    });
    seen.push(alert.id);
  }
  await writeSeen(seen.slice(-80));
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(SEEN, 1);
    request.onupgradeneeded = () => request.result.createObjectStore("ids");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function readSeen() {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction("ids", "readonly");
    const request = tx.objectStore("ids").get("seen");
    request.onsuccess = () => resolve(request.result || []);
    request.onerror = () => reject(request.error);
  });
}

async function writeSeen(ids) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction("ids", "readwrite");
    tx.objectStore("ids").put(ids, "seen");
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}
