"""Step 5 (assignment 19, DEC-109): distribution payments on the standard ``account.payment``.

* X-16…X-21 fields, SM-10-G1 (BR-44, BR-30 payment part), FLD-04 and the posted-payment guards.
* SM-10-G2…G5 through the two approved system effects of Part 08 §8.7:
  - **SE-19 ``payment.handover_effects``**: posting / reversal of a ``day_handover`` payment registers
    or reverts the pre-invoices of exactly that payment's distributor-day, clears the approval on
    reversal, recomputes the day state (SDD-04) and maintains that day's cash-difference activity.
  - **SE-20 ``payment.collection_effects``**: posting / reversal of a ``later_collection`` payment
    registers and links (or reverts and unlinks) exactly the checked collections. The draft selection
    (X-21) never registers or links anything.
* Order inside each standard action (INT-ODOO-05, IG-01): caller checks → module locks → guards re-read →
  ``super()`` → effect. Lock order (L2, Q-S6-02 approved in assignment 21): later-collection payments take
  their collection Business Days (versioned), then the distributor-days (versioned), then their selection
  relation rows, then the collection rows, each set ascending; handover payments take their distributor-days
  only. Everything runs in the request transaction, so a failure anywhere rolls back the accounting entry
  and the module effects together.
* The journal entry of a distribution payment keeps the payment's invariants (assignment 21): its protected
  fields and lines change only under a server-side ``_PaymentAuthority`` scoped to the payments being
  written, created, deleted or moved by their buttons. The standard ``skip_account_move_synchronization``
  context option stays an Odoo synchronization control and grants nothing.
* Live posting stays behind ``DIST_PAYMENT_POSTING_ENABLED`` until the supervisor reviews the candidate
  (assignment 19); changing it is a reviewed code change.
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from .dist_common import dist_state_label

from .dist_common import _SYSTEM_TOKEN, dist_norm

CSH = 'dist_van_sales.group_dist_cashier'
ACC = 'dist_van_sales.group_dist_accountant'

# Release gate (assignment 19): posting distribution payments is released after supervisor review of the
# tested candidate. No user, context or setting can change it.
DIST_PAYMENT_POSTING_ENABLED = True

_AUTHORITY_KEY = 'dist_payment_authority'


class _PaymentAuthority:
    """Server-only authority for delegated journal-entry changes (assignment 21). An instance is put in the
    context only by the payment's own write / create / unlink and by its post / reset / cancel buttons; it
    cannot be built from RPC data. It covers exactly the payments it names (``action`` also allows the entry's
    state change). The creation authority learns the new payment ids while the standard ``create`` links each
    fresh entry to its payment."""
    __slots__ = ('payment_ids', 'action', 'creating')

    def __init__(self, payment_ids=(), action=False, creating=False):
        self.payment_ids = set(payment_ids)
        self.action = action
        self.creating = creating

    def covers(self, payment_id, action=False):
        return bool(payment_id) and payment_id in self.payment_ids and (self.action or not action)


def dist_payment_authority(env):
    auth = env.context.get(_AUTHORITY_KEY)
    return auth if isinstance(auth, _PaymentAuthority) else None

PAYMENT_KINDS = [('day_handover', 'Cash handover'), ('later_collection', 'Later collections')]
_DIST_FIELDS = ('dist_payment_kind', 'dist_distributor_id', 'dist_business_day_id', 'dist_collection_ids')
# FLD-04 / P-S5-01: standard Odoo 17 lets these change on a posted payment; a distribution payment is
# fixed once it leaves draft.
_POSTED_LOCKED = ('amount', 'partner_id', 'currency_id', 'journal_id', 'payment_type', 'partner_type', 'date',
                  'destination_account_id', 'is_internal_transfer', 'payment_method_line_id')


def dist_check_payment_posting_enabled():
    if not DIST_PAYMENT_POSTING_ENABLED:
        raise UserError(_('Posting distribution payments is not enabled yet; it is released after review.'))


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    dist_payment_kind = fields.Selection(PAYMENT_KINDS, string='Distribution payment', index=True, tracking=True)  # X-16
    dist_is_dist_customer = fields.Boolean('Distribution Customer payment', compute='_compute_dist_is_dist_customer')  # FR-CSH-02: show the group
    dist_distributor_id = fields.Many2one('dist.distributor', string='Distributor', index=True, tracking=True)  # X-17
    dist_business_day_id = fields.Many2one('dist.business.day', string='Business Day', index=True, tracking=True,  # X-18
                                           help='For later collections: the Business Day the collections were made.')
    dist_distributor_day_id = fields.Many2one('dist.distributor.day', string='Distributor-day', index=True,  # X-19
                                              compute='_compute_dist_distributor_day_id', store=True)
    dist_warehouse_id = fields.Many2one(related='dist_distributor_day_id.warehouse_id', store=True, index=True,  # X-20
                                        string='Distribution warehouse')
    dist_collection_ids = fields.Many2many('dist.collection', 'dist_payment_collection_rel', 'payment_id',  # X-21
                                           'collection_id', string='Collections to register', copy=False,
                                           help='Draft selection. The collections are registered and linked only '
                                                'when the payment is posted.')

    @api.depends('dist_distributor_id', 'dist_business_day_id')
    def _compute_dist_distributor_day_id(self):
        Day = self.env['dist.distributor.day']
        for pay in self:
            day = Day
            if pay.dist_distributor_id and pay.dist_business_day_id:
                day = Day.search([('distributor_id', '=', pay.dist_distributor_id.id),
                                  ('business_day_id', '=', pay.dist_business_day_id.id)], limit=1)
            pay.dist_distributor_day_id = day

    @api.depends('partner_id', 'payment_type', 'company_id')
    def _compute_dist_is_dist_customer(self):
        """FR-CSH-02: the Distribution fields show (and are required) when the payment is an inbound payment of the
        company's Distribution Customer, whether or not a kind was chosen yet."""
        for pay in self:
            customer = pay.company_id.dist_customer_id
            pay.dist_is_dist_customer = bool(customer) and pay.partner_id == customer and pay.payment_type == 'inbound'

    # ------------------------------------------------------------------ SM-10-G1 (create / write)
    @api.constrains('partner_id', 'payment_type', 'dist_payment_kind', 'dist_distributor_id', 'dist_business_day_id',
                    'currency_id', 'dist_collection_ids')
    def _dist_check_payment_values(self):
        for pay in self:
            customer = pay.company_id.dist_customer_id
            for_customer = bool(customer) and pay.partner_id == customer and pay.payment_type == 'inbound'
            if pay.dist_payment_kind and not for_customer:
                raise ValidationError(_('A distribution payment must be an inbound payment of the Distribution Customer %s.',
                                        customer.display_name or '-'))
            if not (for_customer or pay.dist_payment_kind):
                continue
            if not (pay.dist_payment_kind and pay.dist_distributor_id and pay.dist_business_day_id):
                raise ValidationError(_('Distribution payments need a kind, a distributor and a Business Day.'))
            currency = pay.company_id.dist_pricelist_id.currency_id
            if pay.currency_id != currency:
                raise ValidationError(_('Distribution payments must be in the distribution pricelist currency (%s).',
                                        currency.name or '-'))
            if pay.dist_distributor_id.company_id != pay.company_id or pay.dist_business_day_id.company_id != pay.company_id:
                raise ValidationError(_('The payment, the distributor and the Business Day must belong to the same company.'))
            if pay.dist_collection_ids and pay.dist_payment_kind != 'later_collection':
                raise ValidationError(_('Only a later-collection payment can list collections.'))

    def write(self, vals):
        locked = [n for n in _DIST_FIELDS if n in vals]
        posted_locked = [n for n in _POSTED_LOCKED if n in vals]
        for pay in self:
            if pay.state == 'draft':
                continue
            for name in locked:
                if name == 'dist_collection_ids' or dist_norm(pay[name]) != dist_norm(vals[name]):
                    raise UserError(_('The distribution fields of a payment can be changed only while it is draft '
                                      '(%(payment)s is %(state)s).', payment=pay.display_name,
                                      state=dist_state_label(pay)))
            if pay.dist_payment_kind:
                for name in posted_locked:
                    if dist_norm(pay[name]) != dist_norm(vals[name]):
                        raise UserError(_('A distribution payment that is not draft cannot be changed (%(payment)s is '
                                          '%(state)s).', payment=pay.display_name, state=dist_state_label(pay)))
        drafts = self.filtered(lambda p: p.dist_payment_kind == 'later_collection' and p.state == 'draft')
        if drafts and set(vals) & {'dist_collection_ids', 'dist_distributor_id', 'dist_business_day_id'}:
            drafts._dist_lock_draft_selection(vals)
        auth = _PaymentAuthority(self.ids)
        return super(AccountPayment, self.with_context(**{_AUTHORITY_KEY: auth})).write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if self._dist_any_entry_vals(vals_list):
            raise UserError(_('A distribution payment creates its own journal entry.'))
        auth = _PaymentAuthority(creating=True)
        payments = super(AccountPayment, self.with_context(**{_AUTHORITY_KEY: auth})).create(vals_list)
        return payments.with_env(self.env)      # the authority never leaves this call

    @api.model
    def _dist_any_entry_vals(self, vals_list):
        """Effective values, as the ORM will apply them: explicit values, then context defaults
        (``default_*``) and stored defaults (``ir.default``) through ``default_get`` (assignment 22)."""
        defaults = self.default_get(['dist_payment_kind', 'move_id', 'line_ids'])
        def effective(vals, name):
            return vals[name] if name in vals else defaults.get(name)
        return any(effective(vals, 'dist_payment_kind') and (effective(vals, 'move_id') or effective(vals, 'line_ids'))
                   for vals in vals_list)

    def unlink(self):
        auth = _PaymentAuthority(self.ids)
        return super(AccountPayment, self.with_context(**{_AUTHORITY_KEY: auth})).unlink()

    def _dist_lock_draft_selection(self, vals):
        """Overlapping draft edits of a later-collection selection take the same prefix of the L2 order as
        posting and reversal (Business Days, then distributor-days, versioned; old and new day together), so
        an edit and a post of the same day serialize: the later one fails with 40001 and is retried against
        the committed state."""
        days = self.mapped('dist_distributor_day_id')
        bds = self.mapped('dist_business_day_id')
        if 'dist_business_day_id' in vals or 'dist_distributor_id' in vals:
            Day, BusinessDay = self.env['dist.distributor.day'], self.env['dist.business.day']
            for pay in self:
                bd = BusinessDay.browse(vals['dist_business_day_id'] if 'dist_business_day_id' in vals else pay.dist_business_day_id.id)
                distributor = vals['dist_distributor_id'] if 'dist_distributor_id' in vals else pay.dist_distributor_id.id
                bds |= bd
                if bd and distributor:
                    days |= Day.search([('distributor_id', '=', distributor), ('business_day_id', '=', bd.id)], limit=1)
        bds.check_access_rule('read')
        days.check_access_rule('read')
        bds._dist_lock_versioned()
        days._dist_lock_versioned()

    # ------------------------------------------------------------------ standard actions
    def _dist_payments(self):
        return self.filtered('dist_payment_kind')

    def _dist_check_caller(self):
        """Who may post, reset or cancel (SM-03-T03/T04, SM-05-T02/T03): CSH or ACC with standard rights,
        within record scope (RR-04f-w)."""
        if not (self.env.user.has_group(CSH) or self.env.user.has_group(ACC)):
            raise AccessError(_('Only a Cashier or an Accountant can post, reset or cancel distribution payments.'))
        self.check_access_rights('write')
        self.check_access_rule('write')

    def _dist_days(self):
        days = self.env['dist.distributor.day']
        for pay in self:
            day = pay.dist_distributor_day_id
            if not day:
                raise UserError(_('No distributor-day exists for %(distributor)s in %(business_day)s.',
                                  distributor=pay.dist_distributor_id.display_name, business_day=pay.dist_business_day_id.name))
            day.check_access_rule('read')          # RR-04a
            if day.company_id != pay.company_id:
                raise UserError(_('The payment, the distributor and the Business Day must belong to the same company.'))
            days |= day
        return days

    def _dist_lock(self):
        """L2 lock order (Q-S6-02, approved in assignment 21), after the caller and scope checks:
        1. the collection Business Days of the later-collection payments, ascending (versioned);
        2. the distributor-days of all payments, ascending (versioned, DEC-105);
        3. the selection relation rows of the later-collection payments, ordered by (payment, collection);
        4. the selected, linked and eligible collection rows, ascending, in one statement.
        Nothing is locked before the caller's access is checked; the selection is read only under the
        locks. Returns the locked selection per later-collection payment."""
        days = self._dist_days()                                # RR-04a scope checks, no lock yet
        later = self.filtered(lambda p: p.dist_payment_kind == 'later_collection')
        bds = later.mapped('dist_business_day_id')
        bds.check_access_rule('read')
        bds._dist_lock_versioned()                              # 1
        days._dist_lock_versioned()                             # 2
        selection = {}
        if later:
            self.env.cr.execute('SELECT payment_id, collection_id FROM dist_payment_collection_rel WHERE payment_id IN %s ORDER BY payment_id, collection_id FOR UPDATE', [tuple(later.ids)])  # 3
            rows = self.env.cr.fetchall()
            Collection = self.env['dist.collection']
            for pay in later:
                selection[pay.id] = Collection.browse([c for p, c in rows if p == pay.id])
            selected = Collection.browse([c for _p, c in rows])
            try:
                selected.check_access_rule('read')
            except AccessError:
                raise UserError(_('A selected collection is outside your access; ask an Accountant to correct the '
                                  'selection.')) from None
            collections = selected | later._dist_linked_collections()
            for pay in later:
                collections |= pay._dist_eligible_collections()
            collections._dist_lock()                            # 4 (ascending, one statement)
        self.invalidate_recordset()
        return selection

    def _dist_linked_collections(self):
        return self.env['dist.collection'].search([('payment_id', 'in', self.ids)]) if self.ids else self.env['dist.collection']

    def _dist_eligible_collections(self):
        """SDD-10 (owner decision 2026-11-20): the one later-collection payment of a distributor and collection
        day covers every synced, unlinked collection of that distributor-day. New collections and W-08 both
        take the distributor-day lock, so under that lock this set is fixed. The collections share the day's
        warehouse, so a caller who may read the day reads all of them (RR-04a)."""
        self.ensure_one()
        return self.env['dist.collection'].search([('distributor_day_id', '=', self.dist_distributor_day_id.id),
                                                   ('state', '=', 'synced'), ('payment_id', '=', False)])

    def _dist_check_transition(self, payments, target):
        """The approved effects run only after the standard method really moved exactly these payments and
        their journal entries to ``target`` (assignment 20). Anything else aborts the whole transaction."""
        payments.invalidate_recordset()
        payments.move_id.invalidate_recordset()
        for pay in payments:
            if pay.state != target or pay.move_id.state != target:
                raise UserError(_('The standard %(action)s of %(payment)s did not complete (%(state)s); nothing was '
                                  'registered or reverted.', action=target, payment=pay.display_name, state=pay.move_id.state))

    def action_post(self):
        dist = self._dist_payments()
        if not dist:
            return super().action_post()
        dist._dist_check_caller()
        dist_check_payment_posting_enabled()
        dist = dist.filtered(lambda p: p.state == 'draft')
        dist.flush_recordset()
        selection = dist._dist_lock()
        dist = dist.filtered(lambda p: p.state == 'draft')          # re-read after the lock
        dist._dist_check_post_guards(selection)
        # the records each effect may touch are fixed here, from the checked state
        handovers = dist.filtered(lambda p: p.dist_payment_kind == 'day_handover')
        later = {pay: selection[pay.id] for pay in dist.filtered(lambda p: p.dist_payment_kind == 'later_collection')}
        auth = _PaymentAuthority(self.ids, action=True)
        res = super(AccountPayment, self.with_context(**{_AUTHORITY_KEY: auth})).action_post()
        self._dist_check_transition(dist, 'posted')
        handovers._dist_se19_handover_effects(posted=True)
        for pay, collections in later.items():
            pay._dist_se20_collection_effects(posted=True, collections=collections)
        return res

    def action_draft(self):
        return self._dist_reverse(lambda recs: super(AccountPayment, recs).action_draft(), 'draft')

    def action_cancel(self):
        return self._dist_reverse(lambda recs: super(AccountPayment, recs).action_cancel(), 'cancel')

    # SM-10-G5: a posted later-collection payment is reversed only while its Business Day is open.
    def _dist_reverse(self, standard, target):
        """SM-10-G4/G5: effects only for a posted → draft/cancel transition (a never-posted draft has none,
        Q-S5-07)."""
        dist = self._dist_payments()
        if not dist:
            return standard(self)
        dist._dist_check_caller()
        posted = dist.filtered(lambda p: p.state == 'posted')
        posted._dist_lock()
        posted = posted.filtered(lambda p: p.state == 'posted')       # re-read after the lock
        for pay in posted:
            day = pay.dist_distributor_day_id
            if pay.dist_payment_kind == 'day_handover' and day.state == 'posted':                       # FR-CSH-08
                raise UserError(_('The distributor-day %s is posted; use a correction document.', day.name))
            if pay.dist_payment_kind == 'later_collection' and pay.dist_business_day_id.state == 'closed':  # Q-S5-06
                raise UserError(_('The Business Day %s is closed; use a correction document.', pay.dist_business_day_id.name))
        handovers = posted.filtered(lambda p: p.dist_payment_kind == 'day_handover')
        later = {pay: pay._dist_linked_collections() for pay in posted.filtered(lambda p: p.dist_payment_kind == 'later_collection')}
        res = standard(self.with_context(**{_AUTHORITY_KEY: _PaymentAuthority(self.ids, action=True)}))
        self._dist_check_transition(posted, target)
        handovers._dist_se19_handover_effects(posted=False)
        for pay, collections in later.items():
            pay._dist_se20_collection_effects(posted=False, collections=collections)
        return res

    # SM-10-G3: a later_collection payment posts only for a day that has started closing in an open Business Day.
    def _dist_check_post_guards(self, selection):
        """SM-10-G2/G3 and the §6.3 failure cases, on data re-read under the locks; ``selection`` is the
        complete draft selection read under the relation-row locks."""
        Payment = self.env['account.payment']
        seen = set()
        for pay in self:
            day = pay.dist_distributor_day_id
            key = (day.id, pay.dist_payment_kind)
            other = Payment.search([('dist_distributor_day_id', '=', day.id), ('dist_payment_kind', '=', pay.dist_payment_kind),
                                    ('state', '=', 'posted'), ('id', '!=', pay.id)], limit=1)
            if pay.dist_payment_kind == 'day_handover':
                if day.state not in ('closing', 'pending', 'cleared'):                                   # G2
                    raise UserError(_('A cash handover can be posted only for a Closing, Pending or Cleared distributor-day '
                                      '(%(day)s is %(state)s).', day=day.name, state=day.state))
                if other:                                                                               # BR-26
                    raise UserError(_('The distributor-day %(day)s already has a posted cash handover: %(payment)s.',
                                      day=day.name, payment=other.name))
                if key in seen:
                    raise UserError(_('Only one cash handover can be posted for %s.', day.name))
            else:
                if day.state == 'open':                                                                  # Q-S5-05
                    raise UserError(_('Later collections of %s can be registered after closing has started.', day.name))
                if other:                                                                               # SDD-10
                    raise UserError(_('The distributor-day %(day)s already has a posted later-collection payment: %(payment)s.',
                                      day=day.name, payment=other.name))
                if key in seen:
                    raise UserError(_('Only one later-collection payment can be posted for %s.', day.name))
                if pay.dist_business_day_id.state == 'closed':                                          # Q-S5-06
                    raise UserError(_('The Business Day %s is closed; use a correction document.', pay.dist_business_day_id.name))
                selected = selection.get(pay.id, self.env['dist.collection'])
                if not selected:
                    raise UserError(_('Link at least one collection to the later-collection payment %s.',
                                      pay.display_name))
                total = 0.0
                for col in selected:                                                                    # G3
                    if col.state == 'cancelled':
                        raise UserError(_('Collection %s is cancelled.', col.name))
                    if col.state != 'synced' or col.payment_id:
                        raise UserError(_('Collection %(collection)s is already registered on %(payment)s.',
                                          collection=col.name, payment=col.payment_id.name or '-'))
                    if col.distributor_id != pay.dist_distributor_id:
                        raise UserError(_('Collection %s belongs to another distributor.', col.name))
                    if col.business_day_id != pay.dist_business_day_id or col.company_id != pay.company_id:
                        raise UserError(_('Collection %(collection)s was collected in another Business Day (%(business_day)s).',
                                          collection=col.name, business_day=col.business_day_id.name))
                    total += col.amount
                missing = pay._dist_eligible_collections() - selected                                  # SDD-10
                if missing:
                    raise UserError(_('The later-collection payment of %(day)s must cover every synced collection of the '
                                      'day; missing: %(collections)s.', day=day.name, collections=', '.join(missing.mapped('name'))))
                if pay.currency_id.compare_amounts(pay.amount, total) != 0:                             # FR-COL-04
                    raise UserError(_('The payment amount %(amount)s must equal the total of its collections %(total)s.',
                                      amount=pay.amount, total=pay.currency_id.round(total)))
            seen.add(key)

    # ------------------------------------------------------------------ approved system effects (§8.7)
    # FR-CSH-03 / BR-12: posting a day_handover registers the day's pre-invoices (SM-10-G2); SM-03-T04: its reversal
    # returns them to synced.
    def _dist_se19_handover_effects(self, posted):
        """SE-19 payment.handover_effects (DEC-109). Runs only after a successful standard transition of
        these checked handover payments. Records are derived from the payment's own distributor-day;
        the actor stays the calling user (``sudo()`` keeps ``uid``)."""
        for pay in self:
            day = pay.dist_distributor_day_id
            source, target = ('synced', 'registered') if posted else ('registered', 'synced')
            invoices = self.env['dist.pre.invoice'].search([('distributor_day_id', '=', day.id), ('state', '=', source)])
            elevated = day.sudo()._dist_system()  # SE-19: the caller holds read access only (Part 08 §8.2.1)
            invoices.with_env(elevated.env).write({'state': target})
            if not posted:
                elevated.write({'cash_reason_id': False, 'cash_reason_note': False, 'cash_approved_amount': 0.0,
                                'cash_approved_by_id': False, 'cash_approved_on': False})
            event = (_('cash handover %s posted') if posted else _('cash handover %s reversed')) % pay.name
            elevated._dist_recompute_state(event)
            elevated.invalidate_recordset()

    # SM-05-T03: reversing a later-collection payment returns its collections to synced and clears the payment link.
    def _dist_se20_collection_effects(self, posted, collections):
        """SE-20 payment.collection_effects (DEC-109). ``collections`` are the records checked under the locks
        before the standard transition: on posting the complete selection, on reversal the collections linked
        to this payment. Each is changed exactly once and only from the expected state."""
        self.ensure_one()
        source, values = (('synced', {'state': 'registered', 'payment_id': self.id}) if posted
                          else ('registered', {'state': 'synced', 'payment_id': False}))
        if collections.filtered(lambda c: c.state != source or (c.payment_id != self if not posted else c.payment_id)):
            raise UserError(_('The collections of %s changed during the payment; nothing was registered or reverted.',
                              self.display_name))
        elevated = collections.sudo()._dist_system()  # SE-20: the caller holds read access only
        elevated.write(values)


class AccountMove(models.Model):
    _inherit = 'account.move'

    # assignment 20/21: the journal entry of a distribution payment keeps the payment's invariants
    _DIST_ENTRY_LOCKED = ('partner_id', 'currency_id', 'journal_id', 'date', 'line_ids', 'company_id', 'move_type',
                          'payment_id', 'partner_bank_id', 'invoice_line_ids', 'state')

    def _dist_payment_moves(self):
        return self.filtered(lambda m: m.payment_id.dist_payment_kind)

    def _dist_unauthorized(self, action=False):
        """Entries of distribution payments (draft or not) that the current authority does not cover."""
        auth = dist_payment_authority(self.env)
        return self.filtered(lambda m: m.payment_id and not (auth and auth.covers(m.payment_id.id, action))
                             and m.payment_id.exists() and m.payment_id.dist_payment_kind)

    def _dist_refuse(self, action=False):
        moves = self._dist_unauthorized(action)
        if moves:
            if action:
                raise UserError(_('Use the buttons of the distribution payment %s.', moves[0].payment_id.display_name))
            raise UserError(_('Change the distribution payment %s itself; its journal entry cannot be edited directly.',
                              moves[0].payment_id.display_name))

    def _dist_check_payment_entry(self):
        """Q-S5-04: the journal entry of a distribution payment changes state only through the buttons of
        the payment (which run the guards and effects)."""
        self._dist_refuse(action=True)

    @api.model_create_multi
    def create(self, vals_list):
        # effective payment link: explicit value, else context or stored default (assignment 22)
        default_payment = self.default_get(['payment_id']).get('payment_id')
        payment_ids = [v['payment_id'] if 'payment_id' in v else default_payment for v in vals_list]
        payments = self.env['account.payment'].browse([p for p in payment_ids if isinstance(p, int) and p])
        self.browse()._dist_check_target_payments(payments)
        return super().create(vals_list)

    def _dist_check_target_payments(self, payments):
        auth = dist_payment_authority(self.env)
        for pay in payments.exists().filtered('dist_payment_kind'):
            if not (auth and auth.covers(pay.id)):
                raise UserError(_('Change the distribution payment %s itself; its journal entry cannot be edited directly.',
                                  pay.display_name))

    def _post(self, soft=True):
        if self._dist_payment_moves():
            dist_check_payment_posting_enabled()
            self._dist_check_payment_entry()
        return super()._post(soft=soft)

    def button_draft(self):
        self._dist_check_payment_entry()
        return super().button_draft()

    def button_cancel(self):
        self._dist_check_payment_entry()
        return super().button_cancel()

    def write(self, vals):
        if 'state' in vals:
            self._dist_check_payment_entry()
        if set(self._DIST_ENTRY_LOCKED) & set(vals):
            auth = dist_payment_authority(self.env)
            target = vals.get('payment_id')
            if auth and auth.creating and target:
                # the standard create links each fresh entry (no lines yet) to its new payment
                pay = self.env['account.payment'].browse(target)
                if len(self) == 1 and not self.payment_id and not self.line_ids and pay.move_id == self:
                    auth.payment_ids.add(target)
            self._dist_refuse()
            if 'payment_id' in vals:
                self._dist_check_target_payments(self.env['account.payment'].browse(target or []))
        return super().write(vals)

    def unlink(self):
        self._dist_refuse()
        return super().unlink()


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    _DIST_LINE_LOCKED = ('account_id', 'partner_id', 'debit', 'credit', 'balance', 'amount_currency', 'currency_id',
                         'date', 'move_id', 'company_id', 'display_type', 'tax_ids', 'tax_line_id',
                         'tax_repartition_line_id', 'name', 'date_maturity', 'payment_id')

    @api.model_create_multi
    def create(self, vals_list):
        """Every new line, whatever its source of ``move_id`` (explicit value, ``default_move_id`` context, a stored
        ``ir.default`` or
        the One2many of the entry), on an entry of a distribution payment needs the payment's authority."""
        default_move = self.default_get(['move_id']).get('move_id')        # context and stored defaults
        move_ids = [v['move_id'] if v.get('move_id') else default_move for v in vals_list]
        self.env['account.move'].browse([m for m in move_ids if isinstance(m, int)])._dist_refuse()
        return super().create(vals_list)

    def write(self, vals):
        if set(self._DIST_LINE_LOCKED) & set(vals):
            moves = self.move_id
            if vals.get('move_id'):
                moves |= self.env['account.move'].browse(vals['move_id'])      # relocation: source and target
            moves._dist_refuse()
        return super().write(vals)

    def unlink(self):
        self.move_id._dist_refuse()
        return super().unlink()
