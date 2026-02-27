import { config } from "dotenv";
import express from "express";
import { paymentMiddleware, x402ResourceServer } from "@x402/express";
import { ExactEvmScheme } from "@x402/evm/exact/server";
import { HTTPFacilitatorClient } from "@x402/core/server";

config();

const evmAddress = process.env.EVM_ADDRESS as `0x${string}`;
if (!evmAddress) {
  console.error("Missing EVM_ADDRESS");
  process.exit(1);
}

const facilitatorUrl = process.env.FACILITATOR_URL;
if (!facilitatorUrl) {
  console.error("Missing FACILITATOR_URL");
  process.exit(1);
}

const facilitatorClient = new HTTPFacilitatorClient({ url: facilitatorUrl });

const USDC_BASE_MAINNET = "0x833589fCd6eDb6E08f4c7C32D4f71b54bDa02913";

const app = express();

app.use(
  paymentMiddleware(
    {
      "GET /contribution-proof": {
        accepts: [
          {
            scheme: "exact",
            price: "$0.1",
            network: "eip155:8453",
            asset: USDC_BASE_MAINNET,
            payTo: evmAddress,
            extra: {
              name: "USDC",
              version: "2",
            },
          },
        ],
        description: "Contribution proof",
        mimeType: "application/json",
      },
    },
    new x402ResourceServer(facilitatorClient).register(
      "eip155:8453",
      new ExactEvmScheme(),
    ),
  ),
);

app.get("/contribution-proof", (req, res) => {
  res.send({
    ok: true,
    resource: "colearn-contribution",
  });
});

app.listen(4021, () => {
  console.log(`Server listening at http://localhost:4021`);
});
