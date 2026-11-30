"""Format and integrity check for r04-camp1-dev outputs (no oracle truth included)."""
import csv
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
EXPECTED_COLS = ["rank", "blind_id", "q", "affinity_probability_binary", "status", "hit", "rationale"]
VALID_IDS = {'B4b8e07715948b489', 'B44ac346eeaad08c5', 'B646843a6a5fc14ff', 'B8fccf58361cc9247', 'B79a3b8e0e11e44e9', 'Ba4a13ac9385ef37e', 'B866931fdbd9a3fb5', 'B0a062fd3a0a7dc98', 'Bb7bec4ef323557ae', 'B9b4704ae7fe69999', 'B0e8b01946084cc2d', 'Bbafacd2b76caba71', 'B2437c02f07ecb6ac', 'B856b49d608d02178', 'B71edeea938f52600', 'B4869106004b12454', 'B6a94f2422176c80f', 'Bb760b5be6fb50b2d', 'Be595792a704e9eb9', 'B532bae87cf85c760', 'B0b20655518533ed4', 'B4fc601f49dc8b55c', 'Bd9e19a6678452d14', 'B29169fbfa42796cc', 'Bdec8390042d7c201', 'B1453000c2cd716ca', 'Bc457735b7d1642c0', 'Bf836d83b09b54530', 'Bfe32db60548c0b37', 'Bbeaa241efbfd3b79', 'B07d92809198eb3e3', 'B834b72c912f574d2', 'Bd6911e2f8046fc22', 'Bc883d578dbcc9ca3', 'B67345bfad2696ee2', 'B97ae70965512e0f7', 'Be97c508f381a68a5', 'B1d9a287866c09838', 'Bf1a85b4f12720fc5', 'B3bed348b2947d1a5', 'B2e7a7afacabd7509', 'B7013784a0d59b521', 'Bd21e26fdc9bfc268', 'B6f816ff0b76ce8b5', 'B00f3bc699f6bd70a', 'Bd6bce4afbb8176f3', 'B05a81688c573ea87', 'Bd2eb67680cde3b7a', 'B9066936d0b5e4269', 'Bcdee04b321dd6d26', 'Bf2a19235cadeccfe', 'Bd81b33da3319b89e', 'B0bfca4a03c000e4c', 'Bd4cd9c16ffbd8cd5', 'B44aefdf2bbc96d8b', 'B99cfeeb4b5ff6851', 'B80357d1457144cbb', 'Bdb35f4243880afbb', 'B80ef56b3bfe92a25', 'Bc038179693ccbdc3', 'Bd1eeee4a0e596d12', 'B90354998e6f95a57', 'Bc442cf0f02e98c43', 'Bca2b98a614fd68ac', 'B9441df1d36c4871f', 'B05d2e688ec72857e', 'B61687c4026806d9e', 'B679a860cde72c79e', 'B36e0d590dd7ef201', 'B9c4c781e5e61836b', 'B23a924e2dd30d779', 'B0f0245109f33eb82', 'B5987ae3472c5ef04', 'Bd76341403fd1aeb1', 'B840c315d4c37c943', 'B533201775538886d', 'B1adab7a169455f5f', 'B3df25efc27ceeb91', 'B2a5d266763019477', 'Bd9927ea717a7c444', 'Bbdbcee83e077e760', 'B2b589a718b3b1126', 'Bc46796cade85f9c8', 'B546fed2c1aaea9e3', 'B2269018b339b69b5', 'B69b544850944e0b4', 'B7fbb1575fd3c9f36', 'B04bbedbb9fcdbdd1', 'Bbc5a52ee0d080e2c', 'B0243d823fee6b4d5', 'B35ef2a72bc4df750', 'B2ce7556f7763aeba', 'B6ca33f1a75f6a3d7', 'B79e09e26cfcb4388', 'B4239ccb259f89121', 'B5dc8fb64f0678281', 'B4aa5d49d8fcdded4', 'Bb3b6e501e2cc03b4', 'B3617a718f7f39d3d', 'Be114c3f97403d1a1', 'B9db185f9dee13154', 'Bd6ea4829e59a30bf', 'Ba555261c9a28c6ab', 'B2fc9267cc82581e5', 'B6721c44ef1fc79e0', 'Bbe3527fdaf5e3306', 'B77d039cf38c5737d', 'Be069f33fa267289e', 'B12ceed052fe1f2c5', 'B80ad933981f7d206', 'Bb933bcb73b3fe052', 'B9d1b91cb275aa32f', 'B48c83c81e469492c', 'Bad23307576002ad8', 'B66f79c81f502113c', 'Bc0f5da2f49881617', 'B906408e36a9b42bc', 'B1ee8f907fea9064b', 'Bb5ec0481da8dfe67', 'Bc592d5fea3ef936b', 'B0cf0f8dd999bc6fe', 'B4488ce3ea2a5a847', 'B011bc4c5febe6cbf', 'B163014c34690cd41', 'B4ca99e7dc9155239', 'B49c5ceef818fcd27', 'B1d4eeced1f600ab9', 'B95ffa1348e5dde1b', 'B0b87aea1c56b15aa', 'B15b299697eee36b7', 'B989dd123b03d47a1', 'B151e236f320ddb1f', 'B07f1bf579bc8b082', 'Bacaa4fa78e1b6732', 'Babe0ee548b7ae3b9', 'B11bbf701fefcd2d1', 'Bc366ec1610425f2a', 'B0e7433bbbcb74ba5', 'B3de305f2e034f813', 'B49324f473b397b4c', 'B1c88ad37adcfbbdd', 'B86b1f24de84088b0', 'Beb8d4e138fab71b1', 'Baa5852123b128c9a', 'Baa424fde68dd0ab1', 'B78f6fb27a651a9d4', 'Bf4fc0f6f7b0623a6', 'B6d0c6a49f97f68b1', 'Bf10d83426c2381b1', 'B47e45c988df523ae', 'Bf6482914e9b756b3', 'B088643f342279b5a', 'B3eddbe70706014e2', 'Bbf659b44005f0e2d', 'B19cd07c3e737dbb5', 'B720ca25803f5a591', 'B170e410d80a578af', 'B1c10a520c3911ac1', 'B0f8c61b1a000db7b', 'B9e98e85e413e1fbe', 'B83c771593fa2f8f8', 'Bc0bb5f94a123452b', 'Bc4a328294c12d6fc', 'B4978f55df58c6bdb', 'B49ddfc3435bfe008', 'Ba37f03ea93094814', 'B499f452221445646', 'B29959076055ba0bb', 'Bf60eddb73fa3023b', 'B084f15205563ae97', 'Bc6ada80e30df6980', 'B070754cbd559598b', 'B1983f376dc3bb9e1', 'B9e9a03635444367d', 'B365866690554bf3b', 'B121052ef948539cd', 'Bbc66a7c9ff230f90', 'B7d55e88ba8fd88d1', 'B04c8e420ee19c1fd', 'Be907d949b62d484e', 'Bbb746f5ce167f74a', 'B3f969316a50b375a', 'B714da30b69800116', 'B7e2fbc9395ea35e9', 'B516b55d56835887a', 'Be1951b5322bd899b', 'B6382bebeac4b7d07', 'B022e7d6d2aadb4fe', 'B8e39addb3d2ec547', 'B7874f2cb25d966d5', 'Be904b94de9f54ba6', 'Bcc1053c480d21562', 'B4eae1fba0500f47b', 'Bce7152b47ad852ce', 'B8438be4d5a41f38b', 'Bd6fdffd23b25ad34', 'B060468019a5db80c', 'B0bd6dd61bbedc4dc', 'B1cb1af1e26e88eb3', 'Bb8067a7c72334cc8', 'B00f78b95d0726ffe', 'B2196940137bd45bc', 'Bb8a8e0363dcfd35e', 'B5bf3714f2a5565a5', 'B7cce8e804b4a5515', 'Bd82b9f3daf8cfdeb', 'Be7be0fdbed5ad4da', 'B5930882f3d9f67db', 'Ba7d23679bfab3447', 'B5ab12370517fb324', 'B35f943c40860c5be', 'Bc4b407aee24da891', 'Beae6152bb249b600', 'B0791e9f4de22c935', 'B9ed2d020f11b780e', 'Ba3fd99c30e69f794', 'B2d0977d9a4822683', 'Bc63c83f7dab1140c', 'B9bf9fc9b3a7f0e63', 'B39fc6f0411573975', 'B4bdcb1bd26172c8e', 'Beb5062a506ed849c', 'B1043fa14f9ce420a', 'Bd7870c20d12e869b', 'Bb107ec8458ccf3b8', 'B0dc2c6739a8592e9', 'B5d7fe58883fc52cc', 'Beaf1d67c94b7938d', 'Bd31378ebd8089bcd', 'B54692716d9fb8cb4', 'B66d2973069fe1168', 'B3e7158d150e334c6', 'B3d63a7bf4e437d95', 'Babc03502b1762a45', 'B7575ab56ed8b02a5', 'Bd333eb234fc7ca4c', 'B5c332eb153c3ea26', 'B767aecd303467d5c', 'Bd0ba9d7c0995a69e', 'B920e9cb5b160e031', 'B38647f1db0392106', 'B08b894c20a86518d', 'Bceb1ff2bbb591411', 'B928ae411d0ae46b3', 'B1416a0e659ef26a5', 'B6ff12559599c794a', 'B16263c22f1f4be24', 'B5d50c3a894cc4169', 'Bc742607b408c8c72', 'Bd9017c24a6c73eb2', 'Be3a0a63fc55d256a', 'B0e92023b11a559f7', 'B553aa1684d39e8ed', 'Be55cd268a65e3022', 'B77e529448ccff290', 'Bc2bab0373d604948', 'Badb2cb35c91da0c5', 'B0d786fa0c7c6381f', 'B78ed5b503df7ed24', 'Bcf798e94126ea04f', 'B8242871a273d7413', 'B23aed93209fb3bcd', 'Bb11341da2f5aa9e9', 'B315f99251e926841', 'B805cf252d3cb3377', 'Bcd9248fd0a585ee0', 'B9907df5dd368f9b7'}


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
