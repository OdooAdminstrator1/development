from odoo.tests.common import TransactionCase, new_test_user

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
WHK = 'dist_van_sales.group_dist_keeper'
CSH = 'dist_van_sales.group_dist_cashier'
ACC = 'dist_van_sales.group_dist_accountant'
AUD = 'dist_van_sales.group_dist_auditor'
DST = 'dist_van_sales.group_dist_distributor'


class DistCommon(TransactionCase):
    """Step-1 fixtures (work package §6). Data exists only inside the test transaction.

    C1 = main company with WH1/WH2 (new), C2 = new company with WH3.
    ADM holds only the Distribution Admin group: no Settings, Access-Rights or Inventory
    administrator rights (DEC-101 D1/D2). ADM_UM additionally holds Access Rights
    (``base.group_erp_manager``), which standard Odoo requires to edit user records (FR-USR-01).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.c1 = env.company
        cls.c2 = env['res.company'].create({'name': 'Dist Test C2'})
        Warehouse = env['stock.warehouse']
        cls.wh1 = Warehouse.create({'name': 'Dist WH1', 'code': 'DW1', 'company_id': cls.c1.id})
        cls.wh2 = Warehouse.create({'name': 'Dist WH2', 'code': 'DW2', 'company_id': cls.c1.id})
        cls.wh3 = Warehouse.with_company(cls.c2).create({'name': 'Dist WH3', 'code': 'DW3', 'company_id': cls.c2.id})

        def user(login, groups, companies=None, warehouses=None):
            companies = companies or cls.c1
            u = new_test_user(env, login=login, groups=groups, company_id=companies[0].id,
                              company_ids=[(6, 0, companies.ids)])
            if warehouses:
                u.dist_allowed_warehouse_ids = [(6, 0, warehouses.ids)]
            return u

        cls.adm = user('dist_adm', ADM)
        cls.adm_um = user('dist_adm_um', ADM + ',base.group_erp_manager,base.group_partner_manager')
        cls.adm_c1c2 = user('dist_adm_c1c2', ADM, companies=cls.c1 | cls.c2)
        cls.sup = user('dist_sup', SUP, warehouses=cls.wh1)
        cls.whk = user('dist_whk', WHK, warehouses=cls.wh1)
        cls.csh = user('dist_csh', CSH, warehouses=cls.wh1)
        cls.acc = user('dist_acc', ACC)
        cls.aud = user('dist_aud', AUD)
        cls.sup_aud = user('dist_sup_aud', SUP + ',' + AUD, warehouses=cls.wh1)
        cls.whk_aud = user('dist_whk_aud', WHK + ',' + AUD, warehouses=cls.wh1)
        cls.sales = user('dist_plain_sales', 'sales_team.group_sale_salesman_all_leads')
        cls.erp_mgr = user('dist_erp_mgr', 'base.group_erp_manager')
        cls.sysadmin = user('dist_sysadmin', 'base.group_system')
        cls.dst = new_test_user(env, login='dist_dst', groups='base.group_portal,' + DST)

        Config = env['dist.warehouse.config']
        cls.cfg1 = Config.create({'warehouse_id': cls.wh1.id})
        cls.cfg2 = Config.create({'warehouse_id': cls.wh2.id})
        cls.cfg3 = Config.create({'warehouse_id': cls.wh3.id})

    def counts(self, company=None):
        """Number of stock configuration records (all companies unless given)."""
        env = self.env(su=True)
        dom = [('company_id', '=', company.id)] if company else []
        return {
            'locations': env['stock.location'].with_context(active_test=False).search_count(dom),
            'picking_types': env['stock.picking.type'].with_context(active_test=False).search_count(dom),
            'routes': env['stock.route'].with_context(active_test=False).search_count(dom),
            'rules': env['stock.rule'].with_context(active_test=False).search_count(dom),
        }


class DistMasterCommon(DistCommon):
    """Step-2 fixtures (work package §7). Data exists only in the test transaction.

    FIXTURE-ONLY shortcuts (paths that users cannot take in this version, marked in the code):
    devices are created as superuser (the app login creates them, Step 7); `to_approve` retailers
    are created through the system sentinel (app creation, Step 7); vehicle-distributor links are
    written through the system sentinel (reassignment W-02 is not available yet).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # settings SET-G-01 on both companies (FR-SET-04 / Q-05)
        cls.syp = env.ref('base.SYP')
        cls.syp.active = True
        cls.pl1 = env['product.pricelist'].create({'name': 'Dist PL C1', 'currency_id': cls.syp.id, 'company_id': cls.c1.id})
        cls.pl2 = env['product.pricelist'].create({'name': 'Dist PL C2', 'currency_id': cls.syp.id, 'company_id': cls.c2.id})
        cls.c1.dist_pricelist_id = cls.pl1
        cls.c2.dist_pricelist_id = cls.pl2
        # warehouse configurations (SE-02 by ADM)
        for cfg, user in ((cls.cfg1, cls.adm), (cls.cfg2, cls.adm), (cls.cfg3, cls.adm_c1c2)):
            cfg.with_user(user).with_context(allowed_company_ids=[cfg.company_id.id]).action_initialize()
        Warehouse = env['stock.warehouse']
        cls.wh4 = Warehouse.create({'name': 'Dist WH4', 'code': 'DW4'})
        cls.cfg4 = env['dist.warehouse.config'].create({'warehouse_id': cls.wh4.id})  # uninitialized
        cls.wh5 = Warehouse.create({'name': 'Dist WH5', 'code': 'DW5'})
        cls.cfg5 = env['dist.warehouse.config'].create({'warehouse_id': cls.wh5.id})
        cls.cfg5.with_user(cls.adm).action_initialize()
        cls.cfg5.active = False  # archived (SET-W-05)
        cls.wh6 = Warehouse.create({'name': 'Dist WH6', 'code': 'DW6'})  # no configuration
        # products
        Product = env['product.product']
        cls.prod_a = Product.create({'name': 'Dist Water 1L', 'type': 'product', 'dist_sold_by_distributors': True})
        cls.prod_b = Product.create({'name': 'Dist Juice', 'type': 'product', 'dist_sold_by_distributors': True})
        cls.carton = env['product.packaging'].create({'name': 'Carton', 'product_id': cls.prod_b.id, 'qty': 24})
        cls.prod_c = Product.create({'name': 'Dist not flagged', 'type': 'product'})
        # templates
        Template = env['dist.load.template']
        cls.tpl1 = Template.create({'name': 'Standard van', 'line_ids': [
            (0, 0, {'product_id': cls.prod_a.id, 'quantity': 10}),
            (0, 0, {'product_id': cls.prod_b.id, 'packaging_id': cls.carton.id, 'packaging_qty': 2})]})
        cls.tpl2 = Template.create({'name': 'Small van', 'line_ids': [(0, 0, {'product_id': cls.prod_a.id, 'quantity': 5})]})
        cls.tpl_c2 = Template.with_company(cls.c2).create({'name': 'C2 van', 'company_id': cls.c2.id, 'line_ids': [
            (0, 0, {'product_id': cls.prod_a.id, 'quantity': 1})]})
        # regions
        Region = env['dist.region']
        cls.r1 = Region.create({'name': 'North-1', 'code': 'N1'})
        cls.r2 = Region.create({'name': 'North-2', 'code': 'N2'})
        cls.r_c2 = Region.create({'name': 'C2 region', 'code': 'C2R', 'company_id': cls.c2.id})
        # distributors through W-07 (ADM + Access Rights)
        cls.d1 = cls._make_distributor('Dist One', 'dist_d1', cls.r1)
        cls.d2 = cls._make_distributor('Dist Two', 'dist_d2', cls.r2)
        cls.d3 = cls._make_distributor('Dist Three', 'dist_d3', cls.r1)
        # vehicles (SE-03 by ADM)
        Vehicle = env['dist.vehicle'].with_user(cls.adm)
        cls.v1 = Vehicle.create({'name': 'Van 1', 'plate_number': 'ABC-123', 'home_warehouse_id': cls.wh1.id,
                                 'default_template_id': cls.tpl1.id})
        cls.v2 = Vehicle.create({'name': 'Van 2', 'plate_number': 'XYZ-789', 'home_warehouse_id': cls.wh2.id,
                                 'default_template_id': cls.tpl2.id})
        # FIXTURE-ONLY: vehicle links (W-02 not available)
        cls.v1.sudo()._dist_system().write({'distributor_id': cls.d1.id})
        cls.v2.sudo()._dist_system().write({'distributor_id': cls.d2.id})
        History = env['dist.assignment.history'].with_user(cls.adm)
        History._dist_record_assignment(cls.d1, 'vehicle', vehicle=cls.v1, handover_mode='zero_stock')
        History._dist_record_assignment(cls.d2, 'vehicle', vehicle=cls.v2, handover_mode='zero_stock')
        # FIXTURE-ONLY: devices (created by the app login in Step 7)
        Device = env['dist.device'].sudo()
        cls.dev_a = Device.create({'distributor_id': cls.d1.id, 'device_uid': 'UID-A', 'model': 'Phone A'})
        cls.dev_a._dist_system().write({'state': 'approved', 'token_issued_on': '2026-11-01 08:00:00', 'unsynced_count': 3})
        cls.dev_b = Device.create({'distributor_id': cls.d1.id, 'device_uid': 'UID-B', 'model': 'Phone B'})
        cls.dev_c = Device.create({'distributor_id': cls.d2.id, 'device_uid': 'UID-C', 'model': 'Phone C'})
        cls.dev_c._dist_system().write({'state': 'approved', 'token_issued_on': '2026-11-01 08:00:00'})
        # retailers (office by SUP; FIXTURE-ONLY to_approve proposal of d1)
        Retailer = env['dist.retailer'].with_user(cls.sup)
        cls.rt1 = Retailer.create({'name': 'Ali', 'shop_name': 'Ali Market', 'phone': '+963 11 222 333', 'region_id': cls.r1.id})
        cls.rt_r2 = Retailer.create({'name': 'Omar', 'shop_name': 'Omar Shop', 'phone': '0944000111', 'region_id': cls.r2.id})
        cls.rt_ta = env['dist.retailer']._dist_system().create({
            'name': 'Sami', 'shop_name': 'Sami Kiosk', 'phone': '0933000222', 'region_id': cls.r2.id,
            'approval_state': 'to_approve', 'created_by_type': 'distributor', 'created_by_distributor_id': cls.d1.id})

    @classmethod
    def _make_distributor(cls, name, login, region):
        wiz = cls.env['dist.distributor.account.wizard'].with_user(cls.adm_um).create({
            'name': name, 'login': login, 'password': 'Initial1', 'region_id': region.id, 'phone': '0999'})
        action = wiz.action_create_account()
        return cls.env['dist.distributor'].browse(action['res_id'])


class DistOpsCommon(DistMasterCommon):
    """Step-3 fixtures: complete BD settings on C1 (pricelist, Distribution Customer, price-included
    sale tax), 4 units of prod_a in V1, scrap reasons. Data only in the test transaction."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.customer = env['res.partner'].create({'name': 'Distribution Customer'})
        cls.tax = cls._make_tax(cls.c1)
        cls.c1.write({'dist_customer_id': cls.customer.id, 'dist_sales_tax_id': cls.tax.id})
        env['stock.quant']._update_available_quantity(cls.prod_a, cls.v1.location_id, 4)
        cls.reason = env['dist.scrap.reason'].create({'name': 'Broken', 'code': 'BROKEN'})
        cls.bd = cls._open_bd(cls.sup)

    @classmethod
    def _make_tax(cls, company):
        if not company.country_id:
            company.country_id = cls.env.ref('base.sy')
        group = cls.env['account.tax.group'].create({'name': 'Dist taxes %s' % company.id, 'company_id': company.id,
                                                     'country_id': company.account_fiscal_country_id.id})
        return cls.env['account.tax'].create({'name': 'Dist incl %s' % company.id, 'amount': 15, 'type_tax_use': 'sale',
                                              'price_include': True, 'company_id': company.id, 'tax_group_id': group.id,
                                              'country_id': company.account_fiscal_country_id.id})

    @classmethod
    def _open_bd(cls, user):
        action = cls.env['dist.business.day'].with_user(user).action_open_today()
        return cls.env['dist.business.day'].browse(action['res_id'])

    def _topup(self, user, vehicle=None, quantities=None):
        vehicle = vehicle or self.v1
        Wizard = self.env['dist.topup.wizard'].with_user(user).with_context(default_vehicle_id=vehicle.id)
        wiz = Wizard.create({'vehicle_id': vehicle.id, 'business_day_id': self.bd.id, 'template_id': vehicle.default_template_id.id})
        wiz._onchange_template_id()
        if quantities is not None:
            wiz.line_ids = [(5, 0, 0)] + [(0, 0, {'product_id': p.id, 'quantity': q}) for p, q in quantities]
        action = wiz.action_confirm()
        return self.env['stock.picking'].browse(action['res_id']), wiz
