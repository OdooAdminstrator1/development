import logging

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .data import part08_expected as P8

_logger = logging.getLogger(__name__)
PERM = {'C': 'perm_create', 'R': 'perm_read', 'U': 'perm_write', 'D': 'perm_unlink'}


@tagged('post_install', '-at_install')
class TestSecurityConformance(TransactionCase):
    """FR-SEC-01 (enforced steps), L-GRP-*, SEC-R1, SEC-R2, SEC-R3, L-ACL-dist.warehouse.config,
    RR-01, RR-04d, RR-05, RR-05r (M-11 part), DEC-101 D3/D4.

    Compares the installed groups, ACL rows and record rules of the module with the effective
    Part 08 tables. Rows of later steps are reported as deferred, never silently omitted.
    """

    def _gid(self, code):
        return self.env.ref('dist_van_sales.%s' % P8.CODE_GROUP[code])

    def _xid(self, rec):
        return rec.get_external_id()[rec.id]

    def test_groups_exact(self):
        """L-GRP-*, SEC-R3: 8 groups (7 roles + technical base) with exact implied groups."""
        category = self.env.ref('dist_van_sales.module_category_distribution')
        groups = self.env['res.groups'].search([('category_id', '=', category.id)])
        self.assertEqual({self._xid(g).split('.')[1] for g in groups}, set(P8.GROUPS))
        for xid, implied in P8.GROUPS.items():
            g = self.env.ref('dist_van_sales.%s' % xid)
            self.assertEqual({self._xid(i) for i in g.implied_ids}, implied, xid)

    def test_separation_of_duties(self):
        """SEC-R1: ADM implies neither CSH nor ACC (nor AUD); DST never implies base.group_user."""
        adm = self._gid('ADM')
        for code in ('CSH', 'ACC', 'AUD'):
            self.assertNotIn(self._gid(code), adm.trans_implied_ids, code)
        self.assertNotIn(self.env.ref('base.group_user'), self._gid('DST').trans_implied_ids)

    def _module_access(self):
        acl = self.env['ir.model.access'].search([])
        return acl.filtered(lambda a: self._xid(a).startswith('dist_van_sales.'))

    @staticmethod
    def _enforced(step):
        return isinstance(step, int) and step <= P8.CURRENT_STEP

    def test_acl_exact(self):
        """FR-SEC-01, L-ACL-* of the enforced steps (D3: per-role cells; AUD read via
        group_dist_auditor), SEC-R2 §8.2.2 read rows, wizard ACL; nothing else installed. Cells
        listed in ACL_DEFERRED_CELLS are absent (Q-04)."""
        expected = set()
        for model, (step, cells) in list(P8.ACL_MODULE.items()) + list(P8.ACL_WIZARD.items()):
            if not self._enforced(step):
                continue
            for code, perms in cells.items():
                expected.add((model, P8.CODE_GROUP[code], ''.join(sorted(perms))))
        for model in P8.ACL_STANDARD_READ:
            expected.add((model, 'group_dist_read', 'R'))
        expected.update(P8.ACL_STANDARD_GROUP)
        actual = set()
        for a in self._module_access():
            perms = ''.join(sorted(k for k, f in PERM.items() if a[f]))
            actual.add((a.model_id.model, self._xid(a.group_id).split('.')[1], perms))
        self.assertEqual(actual, expected)
        for (model, code), (perms, _step, _why) in P8.ACL_DEFERRED_CELLS.items():
            acl = self._module_access().filtered(lambda a: a.model_id.model == model and a.group_id == self._gid(code))
            for letter in perms:
                self.assertFalse(any(acl.mapped(PERM[letter])), (model, code, letter))

    def test_acl_deferred_rows_listed(self):
        """FR-SEC-01: every Part 08 row is either enforced now or listed deferred/blocked."""
        report = []
        installed = set(self._module_access().mapped('model_id.model'))
        for model, (step, cells) in list(P8.ACL_MODULE.items()) + list(P8.ACL_WIZARD.items()):
            if self._enforced(step):
                state = 'enforced'
                self.assertIn(model, installed, model)
            else:
                state = step if isinstance(step, str) else 'deferred(step %s)' % step
                self.assertNotIn(model, installed, '%s must not exist yet (%s)' % (model, state))
            report.append('%-34s %s' % (model, state))
        for (model, code), (perms, step, why) in P8.ACL_DEFERRED_CELLS.items():
            report.append('%-34s %s %s deferred(step %s, %s)' % (model, code, perms, step, why))
        for rid, (step, *_rest) in P8.RULES.items():
            report.append('%-34s %s' % (rid, 'enforced' if self._enforced(step) else 'deferred(step %s)' % step))
        for action, state in P8.ACTIONS_LATER.items():
            report.append('%-34s %s' % (action, state))
        _logger.info('FR-SEC-01 coverage (step %s):\n%s', P8.CURRENT_STEP, '\n'.join(report))
        self.assertTrue(report)

    def _rule_groups(self, rule):
        return 'global' if rule['global'] else frozenset(
            k for k, v in P8.CODE_GROUP.items() if self.env.ref('dist_van_sales.' + v) in rule.groups)

    def test_rules_exact(self):
        """RR-01, RR-02a/c/d/e, RR-03, RR-04b/c/d, RR-05, RR-05r of the enforced steps: models,
        groups, perms and domains exactly as Part 08; no other module rule."""
        expected = set()
        for rid, (step, model, groups, perms, domain) in P8.RULES.items():
            if self._enforced(step):
                expected.add((model, 'global' if groups == 'global' else frozenset(groups), perms, domain))
        actual = set()
        for r in self.env['ir.rule'].search([]).filtered(lambda r: self._xid(r).startswith('dist_van_sales.')):
            perms = ''.join(p for p, f in (('r', 'perm_read'), ('w', 'perm_write'), ('c', 'perm_create'), ('u', 'perm_unlink')) if r[f])
            actual.add((r.model_id.model, self._rule_groups(r), perms, r.domain_force))
        self.assertEqual(actual, expected)

    def test_security_only_standard_mechanisms(self):
        """NFR-SEC-06 / DEC-012: roles are res.groups in the Distribution category (no custom RBAC)."""
        self.assertNotIn('dist.role', self.env)
        self.assertEqual(self._gid('ADM')._name, 'res.groups')
