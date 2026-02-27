type JsonRpcResponse<T> = {
  jsonrpc: "2.0";
  id: number;
  result?: T;
  error?: { code: number; message: string };
};

type TransactionReceipt = {
  status?: string;
  transactionHash?: string;
  logs?: Array<{
    address?: string;
    topics?: string[];
    data?: string;
  }>;
};

type TransferMatch = {
  from: string;
  to: string;
  amount: bigint;
  txHash: string;
};

const TRANSFER_TOPIC =
  "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";

function normalizeAddress(addr: string): string {
  return (addr || "").trim().toLowerCase();
}

function hexToBigInt(hex: string): bigint {
  if (!hex) return 0n;
  return BigInt(hex);
}

function padTo64(hex: string): string {
  return hex.replace(/^0x/, "").padStart(64, "0");
}

function parseDecimalToUnits(value: string, decimals: number): bigint {
  const raw = (value || "").trim();
  if (!raw) return 0n;
  const [whole, fraction = ""] = raw.split(".");
  const frac = fraction.padEnd(decimals, "0").slice(0, decimals);
  const combined = `${whole || "0"}${frac}`;
  return BigInt(combined || "0");
}

async function rpcCall<T>(rpcUrl: string, method: string, params: unknown[]): Promise<T> {
  const resp = await fetch(rpcUrl, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
  });
  if (!resp.ok) {
    throw new Error(`RPC error: ${resp.status}`);
  }
  const data = (await resp.json()) as JsonRpcResponse<T>;
  if (data.error) {
    throw new Error(`RPC error: ${data.error.message}`);
  }
  if (data.result === undefined) {
    throw new Error("RPC missing result.");
  }
  return data.result;
}

async function getChainId(rpcUrl: string): Promise<number> {
  const chainIdHex = await rpcCall<string>(rpcUrl, "eth_chainId", []);
  return Number.parseInt(chainIdHex, 16);
}

async function getReceipt(rpcUrl: string, txHash: string): Promise<TransactionReceipt> {
  return await rpcCall<TransactionReceipt>(rpcUrl, "eth_getTransactionReceipt", [txHash]);
}

function decodeTopicAddress(topic?: string): string {
  if (!topic) return "";
  return `0x${topic.replace(/^0x/, "").slice(24)}`.toLowerCase();
}

function findMatchingTransfer(
  receipt: TransactionReceipt,
  usdcAddress: string,
  payTo: string,
  amount: bigint,
): TransferMatch | null {
  const logs = receipt.logs || [];
  const targetContract = normalizeAddress(usdcAddress);
  const targetTo = normalizeAddress(payTo);
  for (const log of logs) {
    if (normalizeAddress(log.address || "") !== targetContract) continue;
    const topics = log.topics || [];
    if (!topics[0] || topics[0].toLowerCase() !== TRANSFER_TOPIC) continue;
    const from = decodeTopicAddress(topics[1]);
    const to = decodeTopicAddress(topics[2]);
    const value = hexToBigInt(log.data || "0x0");
    if (normalizeAddress(to) !== targetTo) continue;
    if (value !== amount) continue;
    return {
      from,
      to,
      amount: value,
      txHash: receipt.transactionHash || "",
    };
  }
  return null;
}

export type VerificationResult =
  | { ok: true; match: TransferMatch; chainId: number }
  | { ok: false; error: string };

export async function verifyUsdcTransfer(args: {
  rpcUrl: string;
  txHash: string;
  usdcAddress: string;
  payTo: string;
  amountDecimal: string;
  decimals: number;
  expectedChainId: number;
}): Promise<VerificationResult> {
  const chainId = await getChainId(args.rpcUrl);
  if (chainId !== args.expectedChainId) {
    return { ok: false, error: `Unexpected chainId ${chainId}.` };
  }
  const receipt = await getReceipt(args.rpcUrl, args.txHash);
  if (!receipt || receipt.status !== "0x1") {
    return { ok: false, error: "Transaction failed or pending." };
  }
  const amount = parseDecimalToUnits(args.amountDecimal, args.decimals);
  const match = findMatchingTransfer(receipt, args.usdcAddress, args.payTo, amount);
  if (!match) {
    return { ok: false, error: "USDC Transfer not found or does not match." };
  }
  return { ok: true, match, chainId };
}

export function buildPaymentRequired(args: {
  usdcAddress: string;
  payTo: string;
  amountDecimal: string;
  decimals: number;
  network: string;
}): {
  scheme: string;
  price: string;
  network: string;
  asset: string;
  amount: string;
  payTo: string;
  extra: { name: string; decimals: number };
} {
  const amount = parseDecimalToUnits(args.amountDecimal, args.decimals);
  return {
    scheme: "erc20-transfer",
    price: `${args.amountDecimal} USDC`,
    network: args.network,
    asset: args.usdcAddress,
    amount: amount.toString(),
    payTo: args.payTo,
    extra: { name: "USDC", decimals: args.decimals },
  };
}

export function encodeTransferCalldata(to: string, amount: bigint): string {
  const selector = "a9059cbb";
  const paddedTo = padTo64(normalizeAddress(to));
  const paddedAmount = padTo64(`0x${amount.toString(16)}`);
  return `0x${selector}${paddedTo}${paddedAmount}`;
}
