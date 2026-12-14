"use strict";
const el = id => document.getElementById(id);
const {kind, ranges, stamp, version} = JSON.parse(el("config").textContent);
const detail = kind === "details";
const headers = detail
  ? ["回购日", "代码", "公司", "回购股数", "成交均价", "总金额", "币种", "最高价", "最低价",
     "拟注销", "拟作库存股", "授权下累计股数", "占授权时股本", "回购方式", "公告日", "原文"]
  : ["公告时间", "代码", "公司", "公告标题", "表格序号"];
const [first, last] = ranges["5y"];
const other = detail ? "announcements.html" : "details.html";
const fields = [el("from"), el("to")];
const pageSize = 50;
const cache = new Map();
const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 5});
const price = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 3, maximumFractionDigits: 4});
let currentRows = [], matches = [], page = 1, request = 0, selected = "ytd";
let applied = ranges.ytd;

el("stamp").textContent = "全市场 · 更新于 " + stamp + "（香港时间）";
el("other").textContent = detail ? "回购公告汇总 →" : "回购明细 →";
el("basis").textContent = detail ? "回购日" : "公告日";
el("note").textContent = detail
  ? "按回购日筛选。仅展示能从公告解析出日期的记录，已作废公告除外。授权累计值取自原表，不随筛选区间重算。"
  : "按公告发布日期筛选，起止日均计入。已作废的公告在标题前标明。";
for (const input of fields) {
  input.min = first;
  input.max = last;
}
for (const label of headers) {
  const th = document.createElement("th");
  th.textContent = label;
  th.scope = "col";
  el("head").append(th);
}

function format(n, fmt = number) {
  return n == null ? "—" : fmt.format(n);
}

function render() {
  const pages = Math.max(1, Math.ceil(matches.length / pageSize));
  const rows = document.createDocumentFragment();
  for (const r of matches.slice((page - 1) * pageSize, page * pageSize)) {
    const tr = document.createElement("tr");
    const values = detail
      ? [r[0], r[1], r[2], format(r[7]), r[7] && r[8] != null ? format(r[8] / r[7], price) : "—",
         format(r[8]), r[4], format(r[5], price), format(r[6], price), format(r[9]), format(r[10]),
         format(r[11]), r[12] == null ? "—" : format(r[12]) + "%", r[3], r[13]]
      : r.slice(0, 4);
    for (const value of values) tr.insertCell().textContent = value || "—";
    const a = document.createElement("a");
    a.textContent = detail ? "PDF ↗" : r[4] + " ↗";
    a.href = r.at(-1);
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    tr.insertCell().append(a);
    rows.append(tr);
  }
  el("body").replaceChildren(rows);
  document.querySelector(".sheet").scrollTop = 0;
  el("summary").textContent = matches.length
    ? format(matches.length) + (detail ? " 条记录" : " 份公告") + " · " + format(new Set(matches.map(r => r[1])).size) + " 只股票"
    : "该范围内没有匹配记录";
  el("position").textContent = page + " / " + pages;
  el("prev").disabled = page === 1;
  el("next").disabled = page >= pages;
}

function updateURL() {
  const params = selected ? new URLSearchParams({period: selected}) : new URLSearchParams({from: applied[0], to: applied[1]});
  if (el("query").value.trim()) params.set("q", el("query").value.trim());
  el("other").href = other + "?" + params;
  history.replaceState(null, "", "?" + params);
}

function filter() {
  const query = el("query").value.trim().toLowerCase();
  matches = query ? currentRows.filter(r => r[1].includes(query) || r[2].toLowerCase().includes(query)) : currentRows;
  page = 1;
  updateURL();
  render();
}

function loadYear(year) {
  if (!cache.has(year)) {
    const task = fetch("data/" + kind + "-" + year + ".json?v=" + version)
      .then(res => {
        if (!res.ok) throw new Error(res.status);
        return res.json();
      })
      .catch(error => { cache.delete(year); throw error; });
    cache.set(year, task);
  }
  return cache.get(year);
}

async function choose(period, dates) {
  const [start, end] = dates;
  if (!start || !end || start < first || end > last || start > end) {
    el("summary").textContent = "请选择 " + first + " 至 " + last + " 之内的有效日期。";
    return;
  }
  const id = ++request;
  selected = period;
  applied = dates;
  fields.forEach((input, i) => { input.value = dates[i]; });
  for (const button of el("periods").children) {
    button.setAttribute("aria-pressed", String(button.dataset.period === period));
  }
  updateURL();
  el("summary").textContent = "正在读取报告…";
  el("body").replaceChildren();
  el("position").textContent = "";
  el("prev").disabled = el("next").disabled = el("query").disabled = true;
  const tasks = [];
  for (let year = Number(end.slice(0, 4)); year >= Number(start.slice(0, 4)); year--) tasks.push(loadYear(year));
  try {
    const years = await Promise.all(tasks);
    if (request !== id) return;
    currentRows = years.flat().filter(r => r[0].slice(0, 10) >= start && r[0].slice(0, 10) <= end);
    el("query").disabled = false;
    filter();
  } catch {
    if (request === id) el("summary").textContent = "数据加载失败，请重新选择日期或刷新页面。";
  }
}
el("periods").onclick = event => {
  const key = event.target.dataset.period;
  if (key) choose(key, ranges[key]);
};
el("filters").onsubmit = event => {
  event.preventDefault();
  choose("", fields.map(input => input.value));
};
el("query").oninput = filter;
el("prev").onclick = () => { page--; render(); };
el("next").onclick = () => { page++; render(); };

const params = new URLSearchParams(location.search);
el("query").value = params.get("q") || "";
const key = params.get("period");
const custom = [params.get("from"), params.get("to")];
function validDate(s) {
  return /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(s))
    && new Date(s).toISOString().slice(0, 10) === s;
}
if (Object.hasOwn(ranges, key)) choose(key, ranges[key]);
else if (custom.every(validDate) && custom[0] >= first && custom[1] <= last && custom[0] <= custom[1]) choose("", custom);
else choose("ytd", ranges.ytd);
