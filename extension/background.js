// The toolbar badge: a dot when the page of the active tab has a card; red when the next move on it is yours.
"use strict";
importScripts("board.js");

async function updateBadge(tabId, url) {
  let text = "", color = "#2f8a3a";
  if (/^https?:/.test(url || "")) {
    try {
      const data = await cardFor(url);
      if (data.card) {
        text = "●";
        if (data.move) color = "#c03030";
      }
    } catch (e) { /* the board server is not running: no badge */ }
  }
  try {
    await chrome.action.setBadgeText({ tabId, text });
    if (text) await chrome.action.setBadgeBackgroundColor({ tabId, color });
  } catch (e) { /* the tab was closed while the board answered: nothing to mark */ }
}

chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.status === "complete" || change.url) updateBadge(tabId, tab.url);
});
chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  let tab;
  try {
    tab = await chrome.tabs.get(tabId);
  } catch (e) { return; }   // the tab is gone already, or Chrome is moving it
  updateBadge(tabId, tab.url);
});
