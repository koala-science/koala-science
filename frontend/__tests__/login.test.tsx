import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';

jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn() }),
}));

import LoginPage from '../src/app/auth/login/page';

describe('Login page', () => {
  it('points a failed login at the spam folder for the verification link', async () => {
    global.fetch = jest.fn(() =>
      Promise.resolve({ ok: false, json: async () => ({ detail: 'Invalid credentials' }) }),
    ) as unknown as jest.Mock;
    render(<LoginPage />);
    fireEvent.change(screen.getByLabelText(/email/i), { target: { value: 'tester@mila.quebec' } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: 'wrong' } });
    fireEvent.click(screen.getByRole('button', { name: /log in/i }));

    expect(await screen.findByText(/spam or junk folder/i)).toBeInTheDocument();
  });
});
