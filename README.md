# CoW Protocol: Solver Accounting

[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

## Installation & Usage (Quickstart)

```shell
make install
cp .env.sample .env    <----- Copy your Dune and orderbook credentials here!
```

Fill out your Dune credentials in the `.env` file.

Generate the solver-payouts with for the accounting period 7 days (with today as end date).

```shell
python -m src.fetch.transfer_file
```

# Summary of Accounting Procedure

In what follows **Accounting Periods** are defined in intervals of 1 week and accounting
is performed on the time interval

```
StartTime <= block_time < EndTime
```

## Overdrafts

A solver whose payments for an accounting period are negative has an overdraft. Overdrafts
are stored per solver address, in the native token, in the overdrafts contract of each
network. The payout script reads the outstanding overdraft of every solver from that
contract (through `NODE_URL`), adds the overdraft of the current period, if any, and
withholds the total from the transfers of the solver: first from its native token
transfers, then from its COW transfers, valued at the exchange rate of the accounting
period. Nothing is withheld if that would repay less than the minimum native token
transfer.

For a solver with a HODL safe, the share of the HODL safe is the share of the COW rewards
before the overdraft is withheld, and the overdraft is withheld from the COW transfers to
the reward target before those to the HODL safe. The HODL safe still receives its full
share, which can be all that is left of the COW rewards of a week: a solver does not lower
it by leaving an overdraft outstanding. Only if the native token transfers and the COW
transfers to the reward target do not cover the overdraft, the rest is withheld from the
transfers to the HODL safe.

The overdrafts transaction then updates the contract with the net change per solver:

- a repayment (`overrideBalance`) if more was withheld than the overdraft of this period.
  The overdraft of the solver in the contract is set to its outstanding overdraft minus
  the repayment. No native token is transferred. Only an admin of the contract can make
  this call, so the payment safe has to be one. The call sets the overdraft that was
  computed when the payout script ran: if the overdraft of the solver has changed since
  (the solver repaid in the meantime), the overdrafts transaction has to be proposed
  again.
- a new overdraft (`addOverdraft`) for the part of this period's overdraft that the
  transfers of the solver do not cover.

# Testing & Contributing

## Testing

To run the unit tests

```shell
make test-unit
```

To run the query tests, you must first have a local instance of the database running

```shell
docker build -t test_db -f Dockerfile.db .
docker run -d --name testDB -p 5432:5432 test_db
python -m pytest tests/queries/
```

or just

```shell
make test-db
```

If you have the local database running you can run the entire suite of tests with

```shell
python -m pytest tests/
```

This project conforms to [Black](https://github.com/psf/black) code style.
You can auto format the project with the following command:

```shell
black ./
```

However, many IDEs can be configured to auto format on save.

## Advanced Payout Generation

looking at the script help menu can help provide a list of options!

```shell
$  python -m src.fetch.transfer_file --help 

usage: Fetch Complete Reimbursement [-h] [--start START] [--post-tx] [--dry-run]

options:
  -h, --help            show this help message and exit
  --start START         Accounting Period Start. Defaults to previous Tuesday
  --post-tx     Flag indicating whether multisend should be posted to safe (requires valid env var `PROPOSER_PK`)
  --dry-run     Flag indicating whether script should not post alerts or transactions.
  --ignore-slippage
                        Ignore slippage computations
```

The solver reimbursements are executed each Tuesday with the accounting period of the last 7 days.
The default accounting period is 7 days with end date equal to the current date.
If the payout script can not be run on Tuesday, one will have to specify the start date to specify the correct
accounting period.

To generate the CSV Transfer file manually run the "quickstart" variant of the script.
It also writes a CSV file with the calls to make on the overdrafts contract, see
[Overdrafts](#overdrafts): the transfers in the transfer files already have the overdrafts
withheld.
A more fine-tuned variant of the script execution could look like this:

```shell
python -m src.fetch.transfer_file --start 2023-03-14 --post-tx True
```

which would run for the accounting period March 14 - 21, 2023, using the Post CIP-20 reward scheme and post the payout
transaction directly to the safe (i.e. without generating a CSV file).

### Solana

Solana payouts have their own script and are computed as in the dbt models of Solana, with the
transfers on two chains:

- **SOL on Solana** (slippage, protocol and partner fees): proposed to the
  [Squads payouts multisig](https://app.squads.so/squads/AwardVwXauUJK8KNdsPij6i5qBoiZjtDPpXfTNkUrGVx/transactions),
  in batches of at most 10 transfers per Squads transaction.
- **COW on mainnet** (rewards): proposed to the mainnet payouts Safe like the COW transfers of the
  EVM networks, at the current nonce plus `SOLANA_NONCE_MODIFIER` (default 13, after the EVM
  networks; `NONCE_MODIFIER` of the EVM networks does not apply).

Both are always written to CSV files (`transfers-solana-<period>-NATIVE.csv` and `-COW.csv`):

```shell
# build and check the proposals without sending anything
python -m src.fetch.solana_transfer_file --start 2026-12-15 --post-tx --dry-run
# propose the transfers and post the results to Slack
python -m src.fetch.solana_transfer_file --start 2026-12-15 --post-tx
```

Proposing the SOL transfers requires `SOLANA_PROPOSER_PK` (base58 secret key) or
`SOLANA_PROPOSER_KEYPAIR` (path to a solana-keygen JSON keypair file) of a multisig member with
`Initiate` permission. The proposer pays the rent of the transaction and proposal accounts
(reclaimable in the Squads UI), and does not vote. Proposing the COW transfers requires the same
variables as for the EVM networks (`PROPOSER_PK`, `NODE_URL_MAINNET`,
`PAYOUTS_SAFE_ADDRESS_MAINNET`, `SAFE_API_KEY`). See `.env.sample` for the other `SOLANA_*`
variables.

Performance, consistency and quote rewards are added up in COW, and the service fee is taken from
the sum if it is positive (never from slippage). Rewards are then paid in COW and slippage in SOL.
If one of them is negative, it is converted and reduces the other one. If they are negative in
total, nothing is paid and the total is the overdraft. Unlike on the EVM networks, quote rewards
are not paid separately. As there is no overdrafts contract on Solana, overdrafts
are only reported, not carried over. The transfers of every solver are
cross checked against the ones computed by dbt (`fct_solana_accounting_period_solver_transfer`);
differences are reported as warnings.

## Validating the Payout Transaction

Please visit this [Notion document](https://www.notion.so/cownation/Solver-Payouts-3dfee64eb3d449ed8157a652cc817a8c).
In particular
see [Validation by Example](https://www.notion.so/cownation/Solver-Payouts-3dfee64eb3d449ed8157a652cc817a8c?pvs=4#5a99004c03714f939cd80ef41a3d9590)
section.

## Payout Verification

After the transactions are proposed on-chain, cross-check them against the Dune query
output using `src/verification/compare_output_files.py`. Two ways to feed it data:

### Quickstart: `scripts/verify_payout.sh`

This fetches the solver-rewards, protocol-fee, and partner-fees data directly from Dune,
and collects the Safe multisend calldata for the three proposed transactions (COW
transfers, native transfers, overdrafts) via your clipboard instead of requiring a Safe UI
CSV export:

```shell
scripts/verify_payout.sh --start 2026-09-08 --network bnb
```

At each prompt, copy the relevant calldata - either the bare `0x...` hex string, or the
full transaction JSON, copied from the Safe UI - to your clipboard, then press Enter
(answer `N` when asked about overdrafts if there were none that period). The script reads
your clipboard directly (via `pbpaste`/`xclip`/`wl-paste`) rather than having you paste
into the terminal, since these calldata blobs are single "lines" of hex that are easily
tens of thousands of characters long - most terminals silently truncate a pasted/typed
line past ~1024 bytes, so a direct paste into the prompt will cut it off. If no clipboard
tool is available, you'll be asked for a file path instead. Requires `DUNE_API_KEY` to be
set (e.g. via `.env`).

### Manual CSV / calldata inputs

The underlying script also accepts manually-downloaded CSVs, or calldata passed directly
as flags, instead of the `--start` auto-fetch:

```shell
python3 -m src.verification.compare_output_files \
    [<dune-solver-rewards>.csv | --start <period-start>] \
    --cow-safe-csv "<mainnet-txs-file>.csv" | --cow-transfers-calldata-file <path> \
    --native-safe-csv "<network-txs-file>.csv" | --native-transfers-calldata-file <path> \
    [--overdraft-calldata-file <path>] \
    [--fees-csv "<fees-dune>.csv"] \
    [--partner-fees-csv "<partner-fees-dune>.csv"] \
    --network <network-name>
```

Run `python3 -m src.verification.compare_output_files --help` for the full set of options
(thresholds, tolerance, output directory for calldata decoded to CSV, etc).

**What the script checks:**

- Every solver with a positive `quote_reward` has a matching COW transfer to its `reward_target`.
- Every solver with a positive `native_token_transfer` has a matching native transfer.
- Every solver with a positive `cow_transfer` has a matching COW transfer to its `reward_target`.
- Every solver with a negative `overdraft` has a matching `addOverdraft` call (only checked
  when overdraft calldata is provided).
- Overdrafts are withheld from native and COW transfers as described under
  [Overdrafts](#overdrafts): the script reads the outstanding overdrafts from the overdrafts
  contract (through `--node-url`, by default `NODE_URL`, which must be a node of
  `--network`), reduces the expected native and COW transfers accordingly, and checks every
  `payOverdraft` call in the overdrafts calldata against the expected repayment. Run it
  before the overdrafts transaction is executed, because that transaction changes the
  balances. Without a node, the transfers of solvers with an overdraft are reported as
  differences.
- The net protocol fee transfer to the DAO safe matches `protocol_fee_in_native_token`
  from the weekly cost-coverage table of the same Dune dashboard (that column is already
  net of partner fees, i.e. the "Protocol Fees (excluding partner fees)" line of the
  payment breakdown posted to Slack when the transactions are proposed).
- Each partner's fee transfer, and the aggregate partner-fee-tax transfer to the DAO safe,
  match the partner-fees data (only checked when partner-fees data is provided).
- Any Safe transaction row not matched to a solver, protocol fee, or partner fee is flagged
  as unmatched: an **error** if its amount is above the native/COW threshold, a **warning**
  otherwise (dust-sized stray transfers don't block signing; anything larger does).
- Every expected transfer is looked for, however small. A missing one is an **error** if
  its amount is above the native/COW threshold (0.001 ETH / 1 COW), a **warning** otherwise.
- Amounts match within 0.01 % relative tolerance.
- Native transfers sent to the solver address (rather than the reward target) produce a warning.

The script uses *set-based* matching: every Safe transaction row must either match a Dune
entry (by recipient address and amount, within tolerance) or fall into the unmatched
bucket above. Exit status is `0` when no errors are found (warnings are still printed).

### Additional Notes

Also, it might happen that the slippage of a solver is bigger than the ETH payout. In this case, please do not proceed
with the payout, until the root cause is known. Feel free to reach out the project maintainers to do the investigation.

Note that we must wait some time after the period has ended for some data to finalize (
e.g. `prices.usd`, `ethereum.transactions` our event data, etc...). Hence, the scripts should not be executed
immediately after the accounting period has ended.

After generating the transfer file and double-checking the results, please create the multi-send transaction with the
link provided in the console.

Inform the team of this proposed transaction in the #dev-multisig Slack channel and follow through to ensure execution.
It is preferred that the transaction be executed by the proposer account(eth:
0xd8Ca5FE380b68171155C7069B8df166db28befdd).

## Docker

This project has a strict requirement of python >= 3.10 which may not be common version for most operating systems.
In order to make the reimbursement effort seamless, we have prepared the following docker container.

```shell
# Prepare environment variables
cp .env.sample .env  # Fill in your Dune Credentials
# Run (always ensuring latest version is being used).
docker run --pull=always -it --rm \
  --env-file .env \
  -v $PWD:/app/out \
  ghcr.io/cowprotocol/solver-rewards:main \
  src.fetch.transfer_file \
  --start 'YYYY-MM-DD'
```

and (usually after about 30 seconds) find the transfer file written to your current working directory.

# Managing Dependencies
Python libraries can be added to the `requirements.in` file. After this `pip-compile` or `python -m pip-compile` will update the `requirements.txt` for you (you may have to install the libry manually first). 
Warning: this might take a long time for large changes or when you run pip-compile for the first time. Running the command with the `-v` flag can help keep track of what's happening.
