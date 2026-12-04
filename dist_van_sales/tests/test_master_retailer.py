from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import DistMasterCommon


@tagged('post_install', '-at_install')
class TestRetailer(DistMasterCommon):
    """M-02, L-CST-M-02, FR-RET-01/02/03/05/10, SM-07-T01/T03, FLD-02, BR-38, Q-04, Q-05, Q-14."""

    def _new(self, user, **vals):
        base = {'name': 'Hadi', 'shop_name': 'Hadi Store', 'phone': '0911 111 111', 'region_id': self.r1.id}
        base.update(vals)
        return self.env['dist.retailer'].with_user(user).create(base)

    def test_office_create(self):
        """FR-RET-01/02, SM-07-T01: ADM and SUP create approved office retailers with a sequence code;
        currency = distribution pricelist currency (Q-05)."""
        for user in (self.sup, self.adm):
            rec = self._new(user, phone='09%s' % user.id)
            self.assertEqual((rec.approval_state, rec.created_by_type), ('approved', 'office'))
            self.assertTrue(rec.ref.startswith('RT-') and len(rec.ref) == 8, rec.ref)
            self.assertEqual(rec.currency_id, self.syp)
            self.assertEqual(rec.display_name, '[%s] Hadi Store – Hadi' % rec.ref)
        for user in (self.whk, self.csh, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self._new(user)

    def test_code_and_server_fields_not_settable(self):
        """FR-RET-02 / FLD-02: code, state and origin fields cannot be supplied or changed, also
        through context defaults, also by ADM."""
        with self.assertRaises(UserError):
            self._new(self.adm, ref='RT-99999')
        self.assertTrue(self._new(self.adm, ref='/', phone='0').ref.startswith('RT-'))  # form placeholder
        with self.assertRaises(UserError):
            self._new(self.adm, approval_state='to_approve')
        with self.assertRaises(UserError):
            self.env['dist.retailer'].with_user(self.adm).with_context(default_created_by_type='distributor').create({
                'name': 'A', 'shop_name': 'B', 'phone': '1', 'region_id': self.r1.id})
        for vals in ({'approval_state': 'rejected'}, {'ref': 'RT-1'}, {'created_by_type': 'distributor'},
                     {'approved_by_id': self.adm.id}, {'client_uuid': 'x'}, {'currency_id': self.c1.currency_id.id}):
            with self.assertRaises(UserError, msg=str(vals)):
                self.rt1.with_user(self.adm).write(vals)

    def test_settings_required(self):
        """Q-05 / FR-SET-04: office creation needs the distribution pricelist of the company."""
        self.c1.dist_pricelist_id = False
        with self.assertRaises(UserError) as cm:
            self._new(self.sup)
        self.assertIn('Distribution pricelist', str(cm.exception))

    def test_duplicate_phone_warning(self):
        """FR-RET-03 / BR-38 / Q-14: same digits → warning list (archived included, same company,
        user visibility); saving is not blocked."""
        dup = self._new(self.sup, phone='+963-11-222333')
        self.assertEqual(dup.duplicate_phone_ids, self.rt1)
        self.rt1.with_user(self.sup).action_archive()
        dup.invalidate_recordset()
        self.assertEqual(dup.duplicate_phone_ids, self.rt1)
        other_company = self.env['dist.retailer']._dist_system().create({
            'name': 'C2', 'shop_name': 'C2', 'phone': '96311222333', 'region_id': self.r_c2.id, 'company_id': self.c2.id})
        dup.invalidate_recordset()
        self.assertNotIn(other_company, dup.duplicate_phone_ids)

    def test_name_search(self):
        """M-02: name search on ref, name, shop_name, phone."""
        Retailer = self.env['dist.retailer'].with_user(self.sup)
        for term in (self.rt1.ref, 'Ali', 'Ali Market', '222 333'):
            self.assertIn(self.rt1.id, [r[0] for r in Retailer.name_search(term)], term)

    def test_approve(self):
        """SM-07-T03 / FR-RET-05: SUP/ADM approve a to-approve retailer; others refused; only from to_approve."""
        for user in (self.whk, self.csh, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self.rt_ta.with_user(user).action_approve()
        self.rt_ta.with_user(self.sup).action_approve()
        self.assertEqual((self.rt_ta.approval_state, self.rt_ta.approved_by_id), ('approved', self.sup))
        self.assertTrue(self.rt_ta.approved_on)
        with self.assertRaises(UserError):
            self.rt_ta.with_user(self.adm).action_approve()

    def test_region_change(self):
        """FR-RET-10 (Step-2 part): ADM and SUP may change the region."""
        self.rt1.with_user(self.sup).region_id = self.r2
        self.assertEqual(self.rt1.region_id, self.r2)
        with self.assertRaises(AccessError):
            self.rt1.with_user(self.whk).region_id = self.r1

    def test_no_delete(self):
        with self.assertRaises(UserError):
            self.rt1.unlink()

    def test_distributor_visibility_and_no_create(self):
        """RR-03 (read) / Q-04: a distributor reads retailers of its region and its own proposals;
        direct creation is refused: DST creates only through the validated sync service (DEC-113 P-12)."""
        dst1 = self.d1.user_id
        visible = self.env['dist.retailer'].with_user(dst1).search([])
        self.assertIn(self.rt1, visible)          # region r1
        self.assertIn(self.rt_ta, visible)        # own proposal in r2
        self.assertNotIn(self.rt_r2, visible)     # r2, not own
        with self.assertRaises(UserError):
            self.env['dist.retailer'].with_user(dst1).create({'name': 'X', 'shop_name': 'Y', 'phone': '1', 'region_id': self.r1.id})
        with self.assertRaises(AccessError):
            self.rt1.with_user(dst1).write({'phone': '2'})

    def test_import_obeys_guards(self):
        """NFR-MIG-01: standard import of regions and retailers goes through the same checks: a
        supplied code or approval state is refused; a plain office row gets the sequence code."""
        res = self.env['dist.region'].with_user(self.adm).load(['name', 'code'], [['Imported region', 'IMP']])
        self.assertFalse(res['messages'], res['messages'])
        Retailer = self.env['dist.retailer'].with_user(self.sup)
        cols = ['name', 'shop_name', 'phone', 'region_id/.id']
        res = Retailer.load(cols, [['Imp', 'Imp Shop', '0900', str(self.r1.id)]])
        self.assertFalse(res['messages'], res['messages'])
        rec = Retailer.browse(res['ids'])
        self.assertTrue(rec.ref.startswith('RT-'))
        self.assertEqual(rec.approval_state, 'approved')
        for extra_col, value in (('ref', 'RT-77777'), ('approval_state', 'to_approve')):
            res = Retailer.load(cols + [extra_col], [['Imp2', 'Imp2 Shop', '0901', str(self.r1.id), value]])
            self.assertTrue(res['messages'], extra_col)
        self.assertFalse(Retailer.search([('name', '=', 'Imp2')]))
