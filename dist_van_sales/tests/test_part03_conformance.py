"""Part 03 data model conformance (M-01 … M-20, L-NOTE-03-8): every field of the Part 03 tables exists on its model
with the stated type and comodel, and a field marked "Req: Yes" (not "(view)") is required at database level. The
expected table is generated from SRS/03_Data_Model.md (SRS 1.18) into ``data/part03_expected.py``."""
from odoo.tests import TransactionCase, tagged

from .data.part03_expected import PART03


@tagged('post_install', '-at_install')
class TestPart03Conformance(TransactionCase):

    def test_part03_fields(self):
        problems = []
        for model, fields_ in sorted(PART03.items()):
            if model not in self.env:
                problems.append('%s: model missing' % model)
                continue
            Model = self.env[model]
            for name, (ftype, comodel, required, source) in sorted(fields_.items()):
                field = Model._fields.get(name)
                if field is None:
                    problems.append('%s.%s: missing (%s)' % (model, name, source))
                    continue
                if ftype == 'x2many-computed':
                    if field.type not in ('one2many', 'many2many') or not field.compute:
                        problems.append('%s.%s: %s, Part 03 a computed relation list (%s)' % (model, name, field.type, source))
                elif ftype and field.type != ftype:
                    problems.append('%s.%s: type %s, Part 03 %s (%s)' % (model, name, field.type, ftype, source))
                if comodel and getattr(field, 'comodel_name', None) != comodel:
                    problems.append('%s.%s: comodel %s, Part 03 %s (%s)' % (model, name, field.comodel_name, comodel, source))
                if required and not field.required:
                    problems.append('%s.%s: not required, Part 03 Req Yes (%s)' % (model, name, source))
        self.assertFalse(problems, '\n' + '\n'.join(problems))

    def test_l_note_03_5_chatter_and_tracking(self):
        """L-NOTE-03-5 / NFR-AUD-01: documents M-12, M-13, M-15, M-17 and master data M-02, M-03, M-04, M-08 inherit
        mail.thread and mail.activity.mixin; their state field (or, without one, their key fields) is tracked."""
        problems = []
        for model in ('dist.business.day', 'dist.distributor.day', 'dist.pre.invoice', 'dist.collection', 'dist.retailer',
                      'dist.distributor', 'dist.vehicle', 'dist.device'):
            Model = self.env[model]
            for parent in ('mail.thread', 'mail.activity.mixin'):
                if not isinstance(Model, self.env.registry[parent]):
                    problems.append('%s does not inherit %s' % (model, parent))
            tracked = [n for n, f in Model._fields.items() if getattr(f, 'tracking', False)]
            state = next((n for n in ('state', 'account_state', 'approval_state') if n in Model._fields), None)
            if (state and state not in tracked) or not tracked:
                problems.append('%s: tracked %s, state %s' % (model, tracked, state))
        self.assertFalse(problems, problems)
