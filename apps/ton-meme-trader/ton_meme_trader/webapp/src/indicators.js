import {
  HistogramSeries,
  LineSeries,
} from "lightweight-charts";
import { PRICE_DECIMALS } from "./lib/format.js";

/* المؤشرات المبنية على السعر (EMA / MACD) تحتاج دقة تصل إلى 8 منازل عشرية. */
const PRICE_FORMAT = {
  type: "price",
  precision: PRICE_DECIMALS,
  minMove: 10 ** -PRICE_DECIMALS,
};

/*
 * TON Mini App - Chart Indicators
 * Compatible with lightweight-charts v5
 *
 * Features:
 * EMA 9 / EMA 21 / EMA 50
 * RSI 14
 * MACD 12 / 26 / 9
 * MACD Histogram
 * Toggle indicators visibility
 */

const INDICATORS = [
  {
    id: "ema9",
    label: "EMA 9",
    color: "#f6c85f",
    defaultOn: true,
  },
  {
    id: "ema21",
    label: "EMA 21",
    color: "#6f9ceb",
    defaultOn: true,
  },
  {
    id: "ema50",
    label: "EMA 50",
    color: "#c792ea",
    defaultOn: false,
  },
  {
    id: "rsi",
    label: "RSI 14",
    color: "#d7a6ff",
    defaultOn: true,
  },
  {
    id: "macd",
    label: "MACD",
    color: "#64b5f6",
    defaultOn: true,
  },
];

function toNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function normalizeCandles(input) {
  if (!Array.isArray(input)) {
    throw new TypeError("Candles must be an array");
  }

  const map = new Map();

  for (const item of input) {
    const time = toNumber(item?.time);
    const open = toNumber(item?.open);
    const high = toNumber(item?.high);
    const low = toNumber(item?.low);
    const close = toNumber(item?.close);

    if (
      time === null ||
      open === null ||
      high === null ||
      low === null ||
      close === null ||
      high < low
    ) {
      continue;
    }

    map.set(time, {
      time,
      open,
      high,
      low,
      close,
    });
  }

  return [...map.values()].sort(
    (a, b) => a.time - b.time
  );
}

/* EMA */

export function emaValues(candles, period) {
  if (candles.length < period) {
    return [];
  }

  const alpha = 2 / (period + 1);

  let previous =
    candles
      .slice(0, period)
      .reduce((sum, candle) => sum + candle.close, 0) /
    period;

  const result = [
    {
      time: candles[period - 1].time,
      value: previous,
    },
  ];

  for (
    let index = period;
    index < candles.length;
    index++
  ) {
    previous =
      candles[index].close * alpha +
      previous * (1 - alpha);

    result.push({
      time: candles[index].time,
      value: previous,
    });
  }

  return result;
}

/* RSI */

export function rsiValues(candles, period = 14) {
  if (candles.length <= period) {
    return [];
  }

  let gains = 0;
  let losses = 0;

  for (let index = 1; index <= period; index++) {
    const change =
      candles[index].close -
      candles[index - 1].close;

    gains += Math.max(change, 0);
    losses += Math.max(-change, 0);
  }

  let averageGain = gains / period;
  let averageLoss = losses / period;

  const result = [];

  function calculateRSI() {
    if (averageLoss === 0) {
      return averageGain === 0 ? 50 : 100;
    }

    const rs = averageGain / averageLoss;

    return 100 - 100 / (1 + rs);
  }

  result.push({
    time: candles[period].time,
    value: calculateRSI(),
  });

  for (
    let index = period + 1;
    index < candles.length;
    index++
  ) {
    const change =
      candles[index].close -
      candles[index - 1].close;

    averageGain =
      (
        averageGain * (period - 1) +
        Math.max(change, 0)
      ) / period;

    averageLoss =
      (
        averageLoss * (period - 1) +
        Math.max(-change, 0)
      ) / period;

    result.push({
      time: candles[index].time,
      value: calculateRSI(),
    });
  }

  return result;
}

/* MACD */

export function macdValues(
  candles,
  fastPeriod = 12,
  slowPeriod = 26,
  signalPeriod = 9
) {
  const fast = new Map(
    emaValues(candles, fastPeriod).map(
      point => [point.time, point.value]
    )
  );

  const slow = new Map(
    emaValues(candles, slowPeriod).map(
      point => [point.time, point.value]
    )
  );

  const macdLine = [];

  for (const candle of candles) {
    if (
      fast.has(candle.time) &&
      slow.has(candle.time)
    ) {
      macdLine.push({
        time: candle.time,
        value:
          fast.get(candle.time) -
          slow.get(candle.time),
      });
    }
  }

  if (macdLine.length < signalPeriod) {
    return {
      macd: [],
      signal: [],
      histogram: [],
    };
  }

  const alpha = 2 / (signalPeriod + 1);

  let signal =
    macdLine
      .slice(0, signalPeriod)
      .reduce((sum, point) => sum + point.value, 0) /
    signalPeriod;

  const signalLine = [
    {
      time: macdLine[signalPeriod - 1].time,
      value: signal,
    },
  ];

  const firstDifference =
    macdLine[signalPeriod - 1].value - signal;

  const histogram = [
    {
      time: macdLine[signalPeriod - 1].time,
      value: firstDifference,
      color:
        firstDifference >= 0
          ? "#26a69a"
          : "#ef5350",
    },
  ];

  for (
    let index = signalPeriod;
    index < macdLine.length;
    index++
  ) {
    signal =
      macdLine[index].value * alpha +
      signal * (1 - alpha);

    signalLine.push({
      time: macdLine[index].time,
      value: signal,
    });

    const difference =
      macdLine[index].value - signal;

    histogram.push({
      time: macdLine[index].time,
      value: difference,
      color:
        difference >= 0
          ? "#26a69a"
          : "#ef5350",
    });
  }

  return {
    macd: macdLine.slice(signalPeriod - 1),
    signal: signalLine,
    histogram,
  };
}

/* Chart Indicators Class */

export class ChartIndicators {
  constructor({
    chart,
    candleSeries,
    container = null,
  }) {
    if (!chart || typeof chart.addSeries !== "function") {
      throw new TypeError(
        "A Lightweight Charts v5 chart instance is required"
      );
    }

    if (
      !candleSeries ||
      typeof candleSeries.setData !== "function"
    ) {
      throw new TypeError(
        "The candlestick series is required"
      );
    }

    this.chart = chart;
    this.candleSeries = candleSeries;
    this.container = container;
    this.candles = [];
    this.series = {};
    this.destroyed = false;

    this.visible = Object.fromEntries(
      INDICATORS.map(item => [
        item.id,
        item.defaultOn,
      ])
    );

    this.createSeries();
    this.renderToolbar();
    this.applyVisibility();
  }

  createSeries() {
    const chart = this.chart;

    this.series.ema9 = chart.addSeries(
      LineSeries,
      {
        color: "#f6c85f",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { ...PRICE_FORMAT },
      }
    );

    this.series.ema21 = chart.addSeries(
      LineSeries,
      {
        color: "#6f9ceb",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { ...PRICE_FORMAT },
      }
    );

    this.series.ema50 = chart.addSeries(
      LineSeries,
      {
        color: "#c792ea",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { ...PRICE_FORMAT },
      }
    );

    this.series.rsi = chart.addSeries(
      LineSeries,
      {
        color: "#d7a6ff",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: true,
        priceFormat: {
          type: "price",
          precision: 2,
          minMove: 0.01,
        },
        autoscaleInfoProvider: original => {
          const info = original();

          if (!info) return info;

          info.priceRange.min = 0;
          info.priceRange.max = 100;

          return info;
        },
      },
      1
    );

    this.series.macd = chart.addSeries(
      LineSeries,
      {
        color: "#64b5f6",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { ...PRICE_FORMAT },
      },
      2
    );

    this.series.macdSignal = chart.addSeries(
      LineSeries,
      {
        color: "#f6c85f",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { ...PRICE_FORMAT },
      },
      2
    );

    this.series.macdHistogram = chart.addSeries(
      HistogramSeries,
      {
        priceLineVisible: false,
        lastValueVisible: false,
        base: 0,
        priceFormat: { ...PRICE_FORMAT },
      },
      2
    );

    this.layoutPanes();
  }

  // يعطي لوحة السعر المساحة الأكبر ويصغّر لوحتي RSI و MACD.
  layoutPanes() {
    const panes = this.chart.panes?.() ?? [];
    const factors = [1, 0.34, 0.42];

    panes.forEach((pane, index) => {
      if (factors[index]) pane.setStretchFactor(factors[index]);
    });
  }

  renderToolbar() {
    if (!this.container) return;

    this.container.replaceChildren();

    this.container.classList.add(
      "chart-indicator-toolbar"
    );

    for (const indicator of INDICATORS) {
      const label = document.createElement("label");

      label.className = "chart-indicator-toggle";

      const input = document.createElement("input");

      input.type = "checkbox";
      input.checked = this.visible[indicator.id];
      input.dataset.indicator = indicator.id;

      input.addEventListener("change", () => {
        this.visible[indicator.id] = input.checked;
        this.applyVisibility();
      });

      const swatch = document.createElement("span");

      swatch.className = "chart-indicator-swatch";
      swatch.style.backgroundColor = indicator.color;

      const text = document.createElement("span");

      text.textContent = indicator.label;

      label.append(input, swatch, text);

      this.container.append(label);
    }
  }

  applyVisibility() {
    for (const id of [
      "ema9",
      "ema21",
      "ema50",
      "rsi",
    ]) {
      this.series[id]?.applyOptions({
        visible: Boolean(this.visible[id]),
      });
    }

    const macdVisible = Boolean(this.visible.macd);

    for (const id of [
      "macd",
      "macdSignal",
      "macdHistogram",
    ]) {
      this.series[id]?.applyOptions({
        visible: macdVisible,
      });
    }

    if (this.container) {
      for (
        const input of
        this.container.querySelectorAll(
          "[data-indicator]"
        )
      ) {
        input.checked = Boolean(
          this.visible[input.dataset.indicator]
        );
      }
    }
  }

  setData(inputCandles) {
    if (this.destroyed) {
      throw new Error(
        "ChartIndicators has been destroyed"
      );
    }

    this.candles = normalizeCandles(inputCandles);

    this.series.ema9.setData(
      emaValues(this.candles, 9)
    );

    this.series.ema21.setData(
      emaValues(this.candles, 21)
    );

    this.series.ema50.setData(
      emaValues(this.candles, 50)
    );

    this.series.rsi.setData(
      rsiValues(this.candles, 14)
    );

    const macd = macdValues(
      this.candles,
      12,
      26,
      9
    );

    this.series.macd.setData(macd.macd);

    this.series.macdSignal.setData(
      macd.signal
    );

    this.series.macdHistogram.setData(
      macd.histogram
    );
  }

  destroy() {
    if (this.destroyed) return;

    for (const series of Object.values(this.series)) {
      try {
        this.chart.removeSeries(series);
      } catch {
        // Chart may already have been removed.
      }
    }

    if (this.container) {
      this.container.replaceChildren();
    }

    this.destroyed = true;
  }
}
