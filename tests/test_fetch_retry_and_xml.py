"""Tests for audit P1/P2 wiring: retry wrappers and XML entity guard."""
import importlib.util
import os
import unittest
from unittest import mock

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPTS = os.path.join(_REPO, "skills", "us-stock-research", "scripts")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


consensus = _load("fetch_consensus_holdings",
                  os.path.join(_SCRIPTS, "fetch_consensus_holdings.py"))
market = _load("fetch_market_sentiment",
               os.path.join(_SCRIPTS, "fetch_market_sentiment.py"))
sec = _load("fetch_sec_filings",
            os.path.join(_SCRIPTS, "fetch_sec_filings.py"))


class RetryWrapperTest(unittest.TestCase):
    def test_consensus_retries_then_succeeds(self):
        seq = [(False, 500, "HTTP 500"), (False, 500, "HTTP 500"),
               (True, 200, "body")]
        with mock.patch.object(consensus, "_http_get_once",
                               side_effect=seq) as m, \
             mock.patch.object(consensus.time, "sleep") as slp:
            ok, status, body = consensus.http_get_simple("http://x", retries=3)
        self.assertTrue(ok)
        self.assertEqual(body, "body")
        self.assertEqual(m.call_count, 3)
        self.assertEqual(slp.call_count, 2)  # exponential backoff sleeps

    def test_consensus_403_not_retried(self):
        with mock.patch.object(consensus, "_http_get_once",
                               return_value=(False, 403, "HTTP 403")) as m, \
             mock.patch.object(consensus.time, "sleep") as slp:
            ok, status, _ = consensus.http_get_simple("http://x", retries=3)
        self.assertFalse(ok)
        self.assertEqual(status, 403)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(slp.call_count, 0)

    def test_market_exhausts_retries(self):
        with mock.patch.object(market, "_http_get_once",
                               return_value=(False, 503, "HTTP 503")) as m, \
             mock.patch.object(market.time, "sleep"):
            ok, status, err = market.http_get("http://x", retries=3)
        self.assertFalse(ok)
        self.assertEqual(status, 503)
        self.assertEqual(m.call_count, 3)
        self.assertIn("503", err)

    def test_market_404_single_attempt(self):
        with mock.patch.object(market, "_http_get_once",
                               return_value=(False, 404, "HTTP 404")) as m, \
             mock.patch.object(market.time, "sleep"):
            market.http_get("http://x", retries=3)
        self.assertEqual(m.call_count, 1)


class XmlEntityGuardTest(unittest.TestCase):
    def test_doctype_rejected(self):
        xml = ('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "y">]>'
               '<ownershipDocument></ownershipDocument>')
        out = sec.parse_form4_xml(xml, "2026-01-01", "acc", "http://w", "http://r")
        self.assertFalse(out["ok"])
        self.assertIn("DOCTYPE/ENTITY", out["error"])
        self.assertEqual(out["accession"], "acc")

    def test_entity_without_doctype_rejected(self):
        xml = ('<?xml version="1.0"?><ownershipDocument>'
               '<!ENTITY sneaky "x"></ownershipDocument>')
        out = sec.parse_form4_xml(xml, "2026-01-01", "acc", "http://w", "http://r")
        self.assertFalse(out["ok"])
        self.assertIn("DOCTYPE/ENTITY", out["error"])

    def test_clean_minimal_xml_parses(self):
        xml = (
            '<?xml version="1.0"?>'
            "<ownershipDocument>"
            "<reportingOwner><reportingOwnerId>"
            "<rptOwnerName>Jane Doe</rptOwnerName>"
            "</reportingOwnerId><reportingOwnerRelationship>"
            "<isDirector>1</isDirector></reportingOwnerRelationship>"
            "</reportingOwner>"
            "<nonDerivativeTable></nonDerivativeTable>"
            "</ownershipDocument>"
        )
        out = sec.parse_form4_xml(xml, "2026-01-01", "acc", "http://w", "http://r")
        self.assertTrue(out["ok"])
        self.assertEqual(out["owner_name"], "Jane Doe")

    def test_security_title_normalized_and_value_rounded(self):
        """实测回归：'Common' 归一为 'Common Stock'（Kress 原文）；value_usd 保留 2 位。"""
        xml = (
            '<?xml version="1.0"?>'
            "<ownershipDocument>"
            "<reportingOwner><reportingOwnerId>"
            "<rptOwnerName>John Smith</rptOwnerName>"
            "</reportingOwnerId><reportingOwnerRelationship>"
            "<isOfficer>1</isOfficer></reportingOwnerRelationship></reportingOwner>"
            "<nonDerivativeTable><nonDerivativeTransaction>"
            "<securityTitle><value>Common</value></securityTitle>"
            "<transactionDate><value>2026-12-14</value></transactionDate>"
            "<transactionCoding><transactionCode>S</transactionCode></transactionCoding>"
            "<transactionAmounts><transactionShares><value>4629</value></transactionShares>"
            "<transactionPricePerShare><value>127.2796</value></transactionPricePerShare>"
            "<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>"
            "</transactionAmounts>"
            "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>100000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>"
            "<ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>"
            "</nonDerivativeTransaction></nonDerivativeTable>"
            "</ownershipDocument>"
        )
        out = sec.parse_form4_xml(xml, "2026-12-16", "acc", "http://w", "http://r")
        self.assertTrue(out["ok"], out.get("error"))
        tx = out["non_derivative_transactions"][0]
        self.assertEqual(tx["security_title"], "Common Stock")
        self.assertEqual(tx["value_usd"], round(4629 * 127.2796, 2))
        self.assertNotIn("00000000001", repr(tx["value_usd"]))


if __name__ == "__main__":
    unittest.main()
