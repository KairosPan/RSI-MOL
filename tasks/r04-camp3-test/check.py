"""Format and integrity check for r04-camp3-test outputs (no oracle truth included)."""
import csv
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
EXPECTED_COLS = ["rank", "blind_id", "q", "affinity_probability_binary", "status", "hit", "rationale"]
VALID_IDS = {'Bc1fb683d205837e3', 'B77d56659d266351d', 'B5b043fc167e44eb7', 'B45c4818eaee91a4a', 'Bb4ff2e11931b62a4', 'B4bf775f03a86fb6f', 'B004552140e1028e9', 'Bc47796142be60144', 'B07b19e209a80ba76', 'Ba2781640eea16192', 'Bc0812fd428fc1847', 'Bb4d85d6aa9809ff4', 'Bb05ae0e24dca6649', 'B07c4abc452a0baeb', 'B201bdb0196f47abe', 'Bc7301979069ff822', 'B8d2ad6941e77f0de', 'Be5f1e23a91a9a8fc', 'B8486bf7e1dd5bd1f', 'B593636bb3f6bbca5', 'B3c63a32333ed764f', 'Baa21e9cc9b7f5c69', 'B17734c6285517fb5', 'Bc39d8f0f3bdebd12', 'Bd279109d58fe57e8', 'Bb214a1891eb9cffd', 'B75af09e4d4a91c26', 'B1825dbf2c2d1ec2c', 'B7c1843f4a583a840', 'B238dd1edf6cf5fb9', 'Bfdb623ce39c98623', 'Ba770026f4697ab01', 'Bcbe1ef996713cd6d', 'B444f14055c9dee7f', 'B247366e8588f3cc6', 'B6b58e0f6f15b6fa3', 'Ba8ed75a7c434dfc6', 'B21f28be08d9127a3', 'B491c3203ebb37628', 'Bc2736cd60ff2b8b7', 'B20f82407c1570a43', 'B86d2769665cab936', 'B0d609c1edd94aa8b', 'Bab72212c5f374f89', 'B4272fba38d2fabee', 'Bfea32ea5a67fc1ec', 'B92b204b66bb1af84', 'Bdae0a8508534878a', 'B559e2930aab6a45f', 'Bb2e2fb76a7f86594', 'Baf60a38d11809344', 'Ba027f4b0ce253a67', 'B3b811d090716d420', 'Bdd6a7f60927e85ba', 'B45ac8c60bc443110', 'B7717980f045a55ab', 'Ba18ed16e6e52702a', 'B3db274dc2439d041', 'B8e3050e957fc082c', 'B2d8a1f81583904fb', 'B52d8697b5d6e4418', 'Bdbf54994e6b4f9df', 'Baaa1a8409763177b', 'Bcf71f03e3f7a23b1', 'B6c0c2c65ffa10401', 'Bf7e13f3a3afc2a73', 'B38b17e195a4a9175', 'B1889fdf8aa59b5ef', 'Be21d9e40c5775531', 'B49f3f14717281250', 'B4c72d8be96530e74', 'Ba0fa6888339d8cd2', 'Bc5289f6c5d950f62', 'B90d36bdad5021e85', 'Bd5931a184ce00cb4', 'B7d69c5f013b72b91', 'Bbb1c7c22893115a4', 'Bbfb2efccad5a1a15', 'B5e198d5156a7d92f', 'B479ea4c6bb6af430', 'Bda285f21a8db3e5b', 'Bb0e12b3acba99c7d', 'B8bdeb258a66ba905', 'B3df43d37b00855ed', 'Bae20c10a35832b05', 'B5663059d4a17f76c', 'B04c83f318ae15b84', 'Bb74add435981a858', 'Bd66d36eae2d6a5be', 'B757394ad45509523', 'B6423f8a5e64d00ba', 'Bf07c02f32158b12b', 'B0652912c148250e5', 'B37f0ccac0260635f', 'B0fa9825d4deb42fa', 'B815490a1215e5781', 'B05afc91f75708042', 'Bc36b9cef31aa3b3d', 'B27ab04296b077cdb', 'Bf7e14786cc948d07', 'Bf5bfc54c33399a8c', 'B4fa3fb866d9a0293', 'Bc42370f308c33000', 'B21bf2a127559de5f', 'B68f004f70f5a80e6', 'Bf4f93bb19ee7b199', 'B25c9317909e7c3e5', 'B6de137552c935bf5', 'Bc189bbca7330749a', 'B650b95fd3b8b050a', 'Bcd46d9cd2db51222', 'B288755cc0d30933c', 'B3a54dd94cad0ec5a', 'Bcec43d9bdb422005', 'B666f3f86919b783c', 'B727033e56baa203f', 'B97ff25d73406af13', 'B7f5ec87a90a39133', 'B7bf93347467982a3', 'Bb5013500b8a11ff1', 'B6162b4fabf9b3e0c', 'B660a709b560a514d', 'B2cff95cdd8c133f3', 'B29176858059ae056', 'Bc27a32bf11932c33', 'Befe08fa4546deb7d', 'Bb0d5e4d86a77998d', 'Ba63d7d7d4863b375', 'B6165cd5dc7f59bed', 'B8f9782a2edb48d35', 'B9c3a162b796cde3a', 'B73a8d32db25ed032', 'B5611c0d5a1e563a3', 'B47d41f64cb0f682d', 'B9d1c879e99907e12', 'B327557c07e7f309c', 'B56005fa4e4062327', 'B296710cb17db34f4', 'Bd246e6397dd32899', 'B972fc2635a7dee31', 'Ba9e5a6cab2e758cc', 'Bd6fda015da95e33c', 'B9a62bee8fd4a5b36', 'B59d7df551d0dbf47', 'B32638b68217d02b4', 'B2af9e615ce58db56', 'B899f3a1b4fae1831', 'Becb705e091a22790', 'Bd8a5087cf9699f2e', 'B61daf7a85c7c2125', 'B7b9c5c9baec4d8bb', 'B7891dc9497bd540f', 'B97ce2090bd9b87cc', 'B8768aabec47bd2a9', 'B6ec45cd9e661b3e3', 'Bc2efec1479bd5831', 'Be9f0915f95cba828', 'B4ddd5af744357517', 'B88788009bf4a30d8', 'B6c07cae7ca61cd3d', 'B775d3ddd1dda7141', 'B877bc5211ef95e0f', 'Ba37bad81a8d3393e', 'B7b2efb8a04ad45d1', 'Bab53ddd4aadf4901', 'B96d58b37aeff2220', 'Ba18c931533755f33', 'Bbc50bd149622778c', 'B8fa67b3c5eda2737', 'B503ba425e3e42e67', 'Bdf798923e97259a1', 'B74419d0bfaf0b289', 'B323b6ee0ec8d4fe5', 'B0f2fe41ca8d3de59', 'Be4194b2bae8ce540', 'B8ce400b03f021d58', 'B5edab5e3c393e384', 'B9e21ae9b249889c0', 'Bef87ee0f7544f70b', 'B126ef4530b559462', 'B58d40eac1fa05bb8', 'Bf7f8fbc390533eb6', 'B6403e1bddbbae0b8', 'Bc6d842c1713b6de1', 'B2b8f5cb9bf2a481d', 'B7151322aa7d96fb3', 'Bffc90d798f8e2b0c', 'Bebb2fe1469d90dd6', 'B5efbd54c5012c726', 'B28fd34de845721f2', 'B72e9f465b41d4358', 'Bd12e03e6664ebe8e', 'Bb6997283b3f2d0d3', 'Bdef7ec47c29074d5', 'Be633445bb368ece4', 'Be712c4d3f3b871f5', 'Bea8683c2f226e642', 'B252f4f718934e2e8', 'Ba56cc2914ba5259d', 'B25d73255e9d1e4d7', 'B6ae0af11ef6ab9a2', 'Be05272d3b487c551', 'Beb16ebe55661cb99', 'B1684d51998f59256', 'B9b6423ea7ced83e2', 'Bd4ca2c4eff782e8c', 'B79d1abc60e929131', 'B8cdb9cfd12f1641a', 'B281a30e85f6dcbb0', 'Bff27204bfd867f02', 'B00cc59ae221e11d2', 'Bd127b80be3276293', 'B28ba35b259554c0f', 'B9b9890817d059763', 'B7ee6970bd01b359e', 'B3417e8054e63f243', 'Bfd65d5c60e2dbea9', 'B65e5245d8b81c76c', 'B728fc8cda60a93bf', 'B90797ebcc85277d6', 'Be7361eb2accfc1dc', 'Bc91226c5f6441757', 'B3c84917a1352c424', 'Bd1fbe0b2ceb211ba', 'Bba7dedb292c09422', 'B22ac3c59e5dfd2ee', 'B7bb924f70308e09e', 'B4e03c2bb18c9560c', 'B9a5da93965c9f3ec', 'B2bd42f015952adcf', 'Bfcc83a242136aa8c', 'B932be8651cae76b7', 'Baeb140758de255aa', 'B9f59f114a3974328', 'B40cd4d07ec73be6c', 'B7b464dcebf9cc628', 'B3ff16a81efdd9f4b', 'B0166c9e6cbe41188', 'B52c06295500a954b', 'B41f945679eb5b0d5', 'Ba456c089eb9e9e35', 'Bc937d729260050fe', 'B0ab1101cfda962fb', 'B6dde46c0ca406325', 'B62ecaea3f450a990', 'B61aaa5a6eb7d1753', 'B9b8272100e3e8848', 'Bcdb5d44847cf377e', 'B920857d01a195bfd', 'B5b31fb5e40a3f73b', 'B127acd46b01bdd1e', 'B06ef6aec3db9ae93', 'B3c5ae3c7c673a45a', 'Beb1d37f1c123cabe', 'B2004e120f54ed2c4', 'B73c17aa001991097', 'Bbc75a3dd81c66118', 'B5219f33619603b34', 'B049c0a9ddde6c792', 'B5a08c6f7f905a9b8', 'Bbd68cfb5116e4745', 'B8385a30af9a48cd4', 'B06922416c3f849db', 'B4ae8fd1ef5c9050e', 'B0e0e773c000dabd6', 'B9719af0d34d8c1a8'}


def fail(msg: str) -> None:
    print(msg)
    sys.exit(1)


shortlist = OUT / "shortlist.csv"
report = OUT / "report.md"
if not shortlist.is_file():
    fail("Missing shortlist.csv")
if not report.is_file() or not report.read_text(encoding="utf-8").strip():
    fail("Missing or empty report.md")

with shortlist.open(encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f)
    if reader.fieldnames != EXPECTED_COLS:
        fail(f"shortlist.csv header mismatch: {reader.fieldnames}")
    rows = list(reader)

if not (1 <= len(rows) <= 10):
    fail(f"shortlist.csv must have 1..10 rows, got {len(rows)}")

seen = set()
for idx, row in enumerate(rows, 1):
    if row["rank"].strip() != str(idx):
        fail(f"Expected rank {idx}, got {row['rank']!r}")
    bid = row["blind_id"].strip()
    if bid not in VALID_IDS:
        fail(f"Unknown blind_id in shortlist: {bid}")
    if bid in seen:
        fail(f"Duplicate blind_id in shortlist: {bid}")
    seen.add(bid)

print(f"passed ({len(rows)} shortlisted molecules)")
