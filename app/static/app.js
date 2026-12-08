// Frontend placeholder script for the Council Invoice Checker.

document.addEventListener("DOMContentLoaded", async () => {
  const statusEl = document.getElementById("status");
  try {
    const response = await fetch("/health");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    statusEl.textContent = `Server status: ${data.status}`;
  } catch (error) {
    statusEl.textContent = "Server status: unavailable";
  }
});
